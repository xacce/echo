"""runner: the loop through its commands, with a stand-in agent and the project's own task types; the parts of the
loop called in this process (retry deadlines, the pick, the TTL check, supervisor cleanup)."""
import io
import json
import os
import random
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from echo.testkit import TestCase, module
from fixture import (BAD_TYPE, CHECK_TYPE, FAILING_TYPE, FULL_TYPE, GATED_TYPE, PLAIN_TYPE, RUN_SECONDS,
                     WISHES_TYPE, RunnerProject, unit_dir)

loop = module("runner.loop")
store_ = module("tasks.store")


class RunnerTestCase(RunnerProject, TestCase):
    """Shared fixture and helpers for the runner's tests."""

    def runner(self, **cfg):
        """The runner's loop in this process, on the project's store."""
        api = self.p.api("runner")
        store = store_.Store(api, scoped=False)
        self.addCleanup(store.close)
        return loop.Runner(api, store, {**api.settings, **cfg}, out=io.StringIO())

    def old_build(self, changes: dict, release: str | None = None) -> str:
        """A set document with `changes` applied (unit -> api, None removes it), in the temp folder."""
        doc = json.loads(self.p.set_path.read_text(encoding="utf-8"))
        for name, api in changes.items():
            if name == "core":
                doc["core"]["api"] = api
            elif api is None:
                doc["units"].pop(name, None)
            else:
                doc["units"][name]["api"] = api
        if release is not None:
            doc["core"]["from"] = release
        path = self.tmp / f"build-{len(list(self.tmp.glob('build-*.json')))}.json"
        path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
        return str(path)

    def newer_unit(self) -> tuple[str, int]:
        """A unit of the set with an api that can be raised from one below it to its current one."""
        units = json.loads(self.p.set_path.read_text(encoding="utf-8"))["units"]
        name = max(units, key=lambda n: (units[n]["api"], n))
        return name, units[name]["api"]

    def branch_pin(self, branch: str, edit) -> None:
        """A branch from main with its echo.pin edited and committed; main is checked out again."""
        self.p.git("checkout", "-q", "-b", branch)
        try:
            edit(self.p.root / "_echo/client/echo.pin")
            if self.p.git("status", "--porcelain", "--", "_echo/client/echo.pin"):
                self.p.git("add", "-A", "--", "_echo/client/echo.pin")
                self.p.git("commit", "-q", "-m", f"pin on {branch}")
        finally:
            self.p.git("checkout", "-q", "main")

    def pending_call(self, r, tid, outcome, until):
        """A real run and prompt, with the client's last JSON line already on disk."""
        self.add("A", "--agent-tag", "work", "--model-tag", "high")
        self.tasks("release", str(tid))
        r.store.move(tid, "work")
        with mock.patch.object(loop.client, "start") as start:
            start.return_value.pid = 123
            r.launch(tid)
        active = next(a for a in r.active.values() if a.task == tid)
        result = {"instance": None, "session": None, "log": active.job["log"], "model": None}
        lines = []
        if outcome != "no_candidate":
            result.update(instance="first", model="initial", session="a" * 32)
            lines.append(json.dumps(result))
        if outcome:
            lines.append(json.dumps(dict(result, outcome=outcome, free_at=until, code=1)))
        active.output.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return active

    def pick_counts(self, ready: list[dict], draws: int) -> dict:
        """`pick_ready` called `draws` times on `ready` with a seeded generator: {id: how often it was picked}."""
        rng, count = random.Random(7), {}
        for _ in range(draws):
            t = loop.pick_ready(ready, rng)["id"]
            count[t] = count.get(t, 0) + 1
        return count


class BranchPinFinishHoldTests(RunnerTestCase):
    """Branch pins and held finishes: a task behind its branch pin or with an unfinished finish waits until it may run."""

    tags = ("cpu-low", "disk-low")

    def test_a_chain_behind_its_branch_pin_waits_and_shows_the_fix(self):
        self.configure(threads=1, poll_seconds=0.05, wait_seconds=0.2)
        self.add("A", "--field", "chain=chain/alpha")
        self.tasks("release", "1")
        unit, current = self.newer_unit()
        old_api = max(1, current - 1)
        old = self.old_build({unit: old_api}, "release:0.0.0")
        self.sql("UPDATE chains SET build=? WHERE root=1", (old,))

        def newer(path):
            doc = json.loads(path.read_text(encoding="utf-8"))
            doc["units"][unit]["api"] = current
            path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
        self.branch_pin("chain/alpha", newer)
        reason = (f"chain #1 runs on release:0.0.0 but its branch needs {unit} api {current} (has {old_api}): "
                  f"python _echo/client/echo.py tasks chain 1 build")
        p = self.bg()
        self.wait(lambda: "waiting" in self.events_now(1), "the chain's build hold")
        self.assertEqual(self.calls(), [])
        self.assertIn(self.task(1)["status"], ("open", "work"))
        self.assertEqual(self.sql("SELECT build FROM chains WHERE root=1")[0][0], old)
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        self.assertIn(reason, [e.get("why") for e in log if e["event"] == "waiting"])
        card = self.echo("tasks", "status").stdout
        self.assertIn(f"#{1} ждёт: {reason}", card)
        self.assertIn(f"#{1} waits: {reason}", card)
        self.tasks("chain", "1", "build")
        self.wait(lambda: len(self.calls()) == 1 and self.task(1)["status"] == "done", "the agent after the move")
        self.stop(p)

    def test_a_held_prepare_step_runs_after_tasks_chain_build(self):
        marker = self.tmp / "prepare-ran"
        self.type_script("stepper", f"""import json, sys
step, data = sys.argv[1], json.loads(sys.stdin.read())
if step == "prepare":
    open({str(marker)!r}, "w", encoding="utf-8").write("ran")
""")
        self.add("A", "--type", "stepper", "--field", "chain=chain/alpha")
        self.tasks("release", "1")
        unit, current = self.newer_unit()
        old = self.old_build({unit: max(1, current - 1)}, "release:0.0.0")
        self.sql("UPDATE chains SET build=? WHERE root=1", (old,))
        self.branch_pin("chain/alpha", lambda path: None)
        self.run_once()
        self.assertFalse(marker.exists())
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.sql("SELECT build FROM chains WHERE root=1")[0][0], old)
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        why = next(e["why"] for e in log if e["event"] == "waiting")
        self.assertIn("python _echo/client/echo.py tasks chain 1 build", why)
        self.tasks("chain", "1", "build")
        self.run_once()
        self.assertEqual(marker.read_text(encoding="utf-8"), "ran")
        self.assertEqual([c["task"] for c in self.calls()], [1])
        self.assertEqual(self.task(1)["status"], "done")

    def test_a_branch_pin_with_the_same_api_and_another_hash_is_not_behind(self):
        self.add("A", "--field", "chain=chain/alpha")
        self.tasks("release", "1")

        unit, _ = self.newer_unit()

        def other_hash(path):
            doc = json.loads(path.read_text(encoding="utf-8"))
            doc["units"][unit]["hash"] = "b" * 64
            path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
        self.branch_pin("chain/alpha", other_hash)
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [1])
        self.assertEqual(self.task(1)["status"], "done")
        events = self.events(1)
        self.assertNotIn("waiting", events)
        self.assertNotIn("build-unchecked", events)

    def test_a_unit_the_build_lacks_holds_the_chain(self):
        self.add("A", "--field", "chain=chain/alpha")
        self.tasks("release", "1")
        doc = json.loads(self.p.set_path.read_text(encoding="utf-8"))
        missing = sorted(doc["units"])[0]
        api = doc["units"][missing]["api"]
        old = self.old_build({missing: None})
        self.sql("UPDATE chains SET build=? WHERE root=1", (old,))
        self.branch_pin("chain/alpha", lambda path: None)
        self.run_once()
        self.assertEqual(self.calls(), [])
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        why = next(e["why"] for e in log if e["event"] == "waiting")
        self.assertIn(f"needs {missing} api {api} (has 0)", why)
        self.assertIn("tasks chain 1 build", why)

    def test_a_branch_without_a_pin_is_not_held_and_the_log_says_why(self):
        self.add("A", "--field", "chain=chain/alpha")
        self.tasks("release", "1")
        self.branch_pin("chain/alpha", lambda path: path.unlink())
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [1])
        self.assertEqual(self.task(1)["status"], "done")
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        unchecked = [e for e in log if e["event"] == "build-unchecked"]
        self.assertEqual(len(unchecked), 1)
        self.assertIn("not checked", unchecked[0]["why"])
        self.assertIn("echo.pin", unchecked[0]["why"])
        self.assertNotIn("waiting", [e["event"] for e in log])

    def test_an_unreadable_branch_pin_is_not_held_and_the_log_says_why(self):
        self.add("A", "--field", "chain=chain/alpha")
        self.tasks("release", "1")
        self.branch_pin("chain/alpha", lambda path: path.write_text("not json\n", encoding="utf-8"))
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [1])
        self.assertEqual(self.task(1)["status"], "done")
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        unchecked = [e for e in log if e["event"] == "build-unchecked"]
        self.assertEqual(len(unchecked), 1)
        self.assertIn("not checked", unchecked[0]["why"])
        self.assertIn("echo.pin", unchecked[0]["why"])
        self.assertNotIn("waiting", [e["event"] for e in log])

    def test_a_chain_behind_its_branch_pin_holds_its_finish_too(self):
        marker = self.tmp / "finish-ran"
        self.type_script("quick", f"""import json, sys
step, data = sys.argv[1], json.loads(sys.stdin.read())
if step == "finish":
    open({str(marker)!r}, "w", encoding="utf-8").write("ran")
""")
        self.add("A", "--type", "quick", "--field", "chain=chain/alpha")
        self.tasks("release", "1")
        unit, current = self.newer_unit()
        old_api = max(1, current - 1)
        old = self.old_build({unit: old_api})
        self.sql("UPDATE chains SET build=? WHERE root=1", (old,))

        def newer(path):
            doc = json.loads(path.read_text(encoding="utf-8"))
            doc["units"][unit]["api"] = current
            path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
        self.branch_pin("chain/alpha", newer)
        r = self.runner(wait_seconds=0)
        task = r.store.get(1)
        r.store.move(1, "work")
        rid = r.runs.add_run(1, cwd=str(self.p.root), request="{}", build=old)
        r.start_finish(task, rid, 0)
        self.assertIn(rid, r.pending_finishes)
        self.assertEqual(r.runs.run(rid)["finish"], "pending")
        self.assertFalse(marker.exists())
        r.store.rebuild(1)
        r.watch_finishes()
        self.assertNotIn(rid, r.pending_finishes)
        self.assertIn(rid, r.finishing)
        deadline = time.time() + 30
        while r.finishing and time.time() < deadline:
            r.watch_finishes()
            time.sleep(0.05)
        self.assertFalse(r.finishing)
        self.assertEqual(marker.read_text(encoding="utf-8"), "ran")

    def test_a_dropped_task_cancels_its_pending_finish_and_recovery_closes_it(self):
        marker = self.tmp / "finish-ran"
        self.type_script("quick", f"""import json, sys
step, data = sys.argv[1], json.loads(sys.stdin.read())
if step == "finish":
    open({str(marker)!r}, "w", encoding="utf-8").write("ran")
""")
        self.add("A", "--type", "quick")
        self.tasks("release", "1")
        r = self.runner(wait_seconds=0)
        r.store.move(1, "work")
        rid = r.runs.add_run(1, cwd=str(self.p.root), request="{}", build=str(self.p.set_path))
        r.runs.end_run(rid, "ended", 0)
        r.mark_pending(rid, 1, 0)
        r.store.move(1, "dropped")
        r.watch_finishes()
        self.assertEqual(r.runs.run(rid)["finish"], "cancelled")
        self.assertNotIn(rid, r.pending_finishes)
        self.assertFalse(marker.exists())
        # a pending finish left in the table for a dropped task is closed on recovery too
        rid2 = r.runs.add_run(1, cwd=str(self.p.root), request="{}", build=str(self.p.set_path))
        r.runs.end_run(rid2, "ended", 0, finish="pending")
        recovered = self.runner(wait_seconds=0)
        recovered.recover()
        self.assertEqual(r.runs.run(rid2)["finish"], "cancelled")
        self.assertNotIn(rid2, recovered.pending_finishes)
        recovered.watch_finishes()
        self.assertFalse(marker.exists())

    def test_pending_finishes_take_free_places_one_by_one(self):
        marks = self.tmp / "finish-marks"
        self.type_script("quick", f"""import json, pathlib, sys
step, data = sys.argv[1], json.loads(sys.stdin.read())
if step == "finish":
    folder = pathlib.Path({str(marks)!r})
    folder.mkdir(parents=True, exist_ok=True)
    (folder / str(data["task"]["id"])).write_text("ran", encoding="utf-8")
""")
        self.add("A", "--type", "quick")
        self.add("B", "--type", "quick")
        self.tasks("release", "1")
        self.tasks("release", "2")
        r = self.runner(threads=1, wait_seconds=0)
        runs = {}
        for tid in (1, 2):
            rid = r.runs.add_run(tid, cwd=str(self.p.root), request="{}", build=str(self.p.set_path))
            r.runs.end_run(rid, "ended", 0)
            r.mark_pending(rid, tid, 0)
            runs[tid] = rid

        class Busy:
            def poll(self):
                return None
        r.finishing[999] = loop.Finishing(999, 99, 0, Busy(), io.StringIO(), self.tmp / "busy.log")
        r.watch_finishes()
        self.assertEqual(set(r.pending_finishes), set(runs.values()))
        del r.finishing[999]
        r.watch_finishes()
        self.assertEqual(len(r.finishing), 1)
        self.assertEqual(len(r.pending_finishes), 1)
        deadline = time.time() + 30
        while (r.finishing or r.pending_finishes) and time.time() < deadline:
            r.watch_finishes()
            time.sleep(0.05)
        self.assertFalse(r.finishing)
        self.assertFalse(r.pending_finishes)
        self.assertEqual({p.name for p in marks.iterdir()}, {"1", "2"})

    def test_a_suspended_chain_keeps_its_pending_finish_until_resume(self):
        marker = self.tmp / "finish-ran"
        self.type_script("quick", f"""import json, sys
step, data = sys.argv[1], json.loads(sys.stdin.read())
if step == "finish":
    open({str(marker)!r}, "w", encoding="utf-8").write("ran")
""")
        self.add("A", "--type", "quick")
        self.tasks("release", "1")
        r = self.runner(wait_seconds=0)
        rid = r.runs.add_run(1, cwd=str(self.p.root), request="{}", build=str(self.p.set_path))
        r.runs.end_run(rid, "ended", 0)
        r.mark_pending(rid, 1, 0)
        r.store.suspend(1, True)
        r.watch_finishes()
        self.assertIn(rid, r.pending_finishes)
        self.assertEqual(r.runs.run(rid)["finish"], "pending")
        self.assertFalse(marker.exists())
        self.assertEqual(r.runs.finishing(), [])
        self.assertEqual(r.runs.in_flight(), [])
        self.assertEqual(loop.status(r.store)["finishing"], [])
        r.store.suspend(1, False)
        r.watch_finishes()
        deadline = time.time() + 30
        while r.finishing and time.time() < deadline:
            r.watch_finishes()
            time.sleep(0.05)
        self.assertFalse(r.finishing)
        self.assertEqual(marker.read_text(encoding="utf-8"), "ran")

    def test_a_pending_finish_in_the_table_is_recovered_and_run(self):
        marker = self.tmp / "finish-ran"
        self.type_script("quick", f"""import json, sys
step, data = sys.argv[1], json.loads(sys.stdin.read())
if step == "finish":
    open({str(marker)!r}, "w", encoding="utf-8").write("ran")
""")
        self.add("A", "--type", "quick")
        self.tasks("release", "1")
        r = self.runner(wait_seconds=0)
        rid = r.runs.add_run(1, cwd=str(self.p.root), request="{}", build=str(self.p.set_path))
        r.runs.end_run(rid, "ended", 0, finish="pending")
        r.recover()
        self.assertIn(rid, r.pending_finishes)
        self.assertEqual(r.runs.run(rid)["finish"], "pending")
        self.assertIn("recover-finish", [e["event"] for e in r.runs.events(1)])
        r.watch_finishes()
        deadline = time.time() + 30
        while r.finishing and time.time() < deadline:
            r.watch_finishes()
            time.sleep(0.05)
        self.assertFalse(r.finishing)
        self.assertEqual(marker.read_text(encoding="utf-8"), "ran")

    def test_the_branch_tip_is_refreshed_origin_unless_local_is_ahead(self):
        self.add("A", "--field", "chain=chain/alpha")
        self.tasks("release", "1")
        unit, current = self.newer_unit()
        old_api = max(1, current - 1)
        old = self.old_build({unit: old_api}, "release:0.0.0")
        self.sql("UPDATE chains SET build=? WHERE root=1", (old,))
        origin = self.tmp / "origin.git"
        subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
        self.p.git("remote", "add", "origin", str(origin))
        self.p.git("push", "-q", "origin", "main")
        pin = self.p.root / "_echo/client/echo.pin"

        def set_api(api):
            doc = json.loads(pin.read_text(encoding="utf-8"))
            doc["units"][unit]["api"] = api
            pin.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
        self.p.git("checkout", "-q", "-b", "chain/alpha")
        set_api(old_api)
        self.p.git("add", "--", "_echo/client/echo.pin")
        self.p.git("commit", "-q", "-m", "old pin")
        old_tip = self.p.git("rev-parse", "HEAD")
        set_api(current)
        self.p.git("add", "--", "_echo/client/echo.pin")
        self.p.git("commit", "-q", "-m", "new pin")
        new_tip = self.p.git("rev-parse", "HEAD")
        self.p.git("checkout", "-q", "main")
        self.p.git("branch", "-f", "chain/alpha", old_tip)
        self.p.git("push", "-q", "origin", f"{new_tip}:refs/heads/chain/alpha")
        self.run_once()  # stale local branch, newer refreshed origin tip
        self.assertEqual(self.calls(), [])
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        why = next(e["why"] for e in log if e["event"] == "waiting")
        self.assertIn(f"needs {unit} api {current} (has {old_api})", why)
        self.p.git("push", "-q", "--force", "origin", f"{old_tip}:refs/heads/chain/alpha")
        self.p.git("branch", "-f", "chain/alpha", new_tip)
        self.run_once()  # local merge-dev ahead of origin counts
        self.assertEqual(self.calls(), [])
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        self.assertTrue(any(e["event"] == "waiting" and f"needs {unit} api {current}" in e.get("why", "")
                            for e in log))

    def test_a_failed_fetch_does_not_use_a_stale_remote_tracking_ref(self):
        self.add("A", "--field", "chain=chain/alpha")
        self.tasks("release", "1")
        unit, current = self.newer_unit()
        old = self.old_build({unit: max(1, current - 1)}, "release:0.0.0")
        self.sql("UPDATE chains SET build=? WHERE root=1", (old,))
        origin = self.tmp / "origin.git"
        subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
        self.p.git("remote", "add", "origin", str(origin))
        self.p.git("push", "-q", "origin", "main")
        self.branch_pin("chain/alpha", lambda path: None)
        self.p.git("push", "-q", "origin", "chain/alpha")
        self.p.git("fetch", "-q", "origin", "chain/alpha")  # leave the remote tracking ref behind
        subprocess.run(["git", "-C", str(origin), "update-ref", "-d", "refs/heads/chain/alpha"], check=True)
        self.p.git("branch", "-D", "chain/alpha")
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [1])
        self.assertEqual(self.task(1)["status"], "done")
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        unchecked = [e for e in log if e["event"] == "build-unchecked"]
        self.assertEqual(len(unchecked), 1)
        self.assertIn("not checked", unchecked[0]["why"])
        self.assertIn("cannot be fetched from origin", unchecked[0]["why"])
        self.assertNotIn("waiting", [e["event"] for e in log])

    def test_an_invalid_utf8_pin_is_journaled_unchecked(self):
        self.add("A", "--field", "chain=chain/alpha")
        self.tasks("release", "1")

        def invalid(path):
            head = b'{"client":1,"set":1,"core":{"from":"git:https://example/'
            tail = (b'@' + b"a" * 40 + b'","api":99,"hash":"' + b"b" * 64 + b'"},"units":{}}')
            path.write_bytes(head + b"\xff" + tail)
        self.branch_pin("chain/alpha", invalid)
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [1])
        self.assertEqual(self.task(1)["status"], "done")
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        unchecked = [e for e in log if e["event"] == "build-unchecked"]
        self.assertEqual(len(unchecked), 1)
        self.assertIn("not valid UTF-8", unchecked[0]["why"])
        self.assertNotIn("waiting", [e["event"] for e in log])

    def test_a_claim_dropped_or_suspended_during_the_branch_check_does_not_run(self):
        marker = self.tmp / "prepare-ran"
        self.type_script("stepper", f"""import json, sys
step, data = sys.argv[1], json.loads(sys.stdin.read())
if step == "prepare":
    open({str(marker)!r}, "w", encoding="utf-8").write("ran")
""")
        self.add("A", "--type", "stepper", "--field", "chain=chain/alpha")
        self.tasks("release", "1")
        r = self.runner(wait_seconds=0)

        def drop(task):
            r.store.move(1, "dropped")
            return "the branch pin needs a newer api"
        with mock.patch.object(r, "chain_hold", side_effect=drop):
            r.take()
        self.assertEqual(self.task(1)["status"], "dropped")
        self.assertFalse(marker.exists())
        self.assertEqual(self.calls(), [])

        self.add("B", "--type", "stepper", "--field", "chain=chain/beta")
        self.tasks("release", "2")

        def suspend(task):
            r.store.suspend(2, True)
            return None
        with mock.patch.object(r, "chain_hold", side_effect=suspend):
            r.take()
        self.assertEqual(self.task(2)["status"], "open")
        self.assertFalse(marker.exists())
        self.assertEqual(self.calls(), [])

    def test_a_dropped_task_is_not_returned_to_repeat_and_a_suspended_finish_does_not_start(self):
        self.add("A", "--field", "chain=chain/alpha")
        self.tasks("release", "1")
        self.tasks("move", "1", "work")
        self.tasks("move", "1", "repeat")
        marker = self.tmp / "finish-ran"
        self.type_script("quick", f"""import json, sys
step, data = sys.argv[1], json.loads(sys.stdin.read())
if step == "finish":
    open({str(marker)!r}, "w", encoding="utf-8").write("ran")
""")
        r = self.runner(wait_seconds=0)

        def drop(task):
            r.store.move(1, "dropped")
            return "the branch pin needs a newer api"
        with mock.patch.object(r, "chain_hold", side_effect=drop):
            r.take()
        self.assertEqual(self.task(1)["status"], "dropped")

        self.add("B", "--type", "quick", "--field", "chain=chain/beta")
        self.tasks("release", "2")
        rid = r.runs.add_run(2, cwd=str(self.p.root), request="{}", build=str(self.p.set_path))
        r.runs.end_run(rid, "ended", 0)

        def suspend(task):
            r.store.suspend(2, True)
            return None
        with mock.patch.object(r, "chain_hold", side_effect=suspend):
            r.start_finish(r.store.get(2), rid, 0)
        self.assertIn(rid, r.pending_finishes)
        self.assertEqual(r.runs.run(rid)["finish"], "pending")
        self.assertNotIn(rid, r.finishing)
        self.assertFalse(marker.exists())

        r.store.suspend(2, False)
        r.store.move(2, "work")

        def drop_finish(task):
            r.store.move(2, "dropped")
            return "the branch pin needs a newer api"
        with mock.patch.object(r, "chain_hold", side_effect=drop_finish):
            r.start_finish(r.store.get(2), rid, 0)
        self.assertEqual(r.runs.run(rid)["finish"], "cancelled")
        self.assertNotIn(rid, r.pending_finishes)
        self.assertFalse(marker.exists())

    def test_a_branchless_root_does_not_inherit_a_prerequisites_branch(self):
        self.add("Work", "--field", "chain=chain/old")
        self.tasks("release", "1")
        self.tasks("move", "1", "work")
        self.tasks("move", "1", "done")
        self.add("Follow", "--dep", "1")
        self.tasks("release", "2")
        unit, current = self.newer_unit()
        old = self.old_build({unit: max(1, current - 1)}, "release:0.0.0")
        self.sql("UPDATE chains SET build=? WHERE root=2", (old,))
        self.branch_pin("chain/old", lambda path: None)
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [2])
        self.assertEqual(self.task(2)["status"], "done")

    def test_an_invalid_pin_schema_is_journaled_unchecked_and_does_not_hold(self):
        self.add("A", "--field", "chain=chain/alpha")
        self.tasks("release", "1")
        self.branch_pin("chain/alpha", lambda path: path.write_text(
            json.dumps({"core": {"api": 99}, "units": {}}) + "\n", encoding="utf-8"))
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [1])
        self.assertEqual(self.task(1)["status"], "done")
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        unchecked = [e for e in log if e["event"] == "build-unchecked"]
        self.assertEqual(len(unchecked), 1)
        self.assertIn("not checked", unchecked[0]["why"])
        self.assertIn("not a pin", unchecked[0]["why"])
        self.assertNotIn("waiting", [e["event"] for e in log])

    def test_an_undecodable_build_blocks_the_task_instead_of_crashing_the_runner(self):
        self.add("A", "--field", "chain=chain/alpha")
        self.tasks("release", "1")
        bad = self.tmp / "bad-build.json"
        bad.write_bytes(b"\xff\xfe\x00")
        self.sql("UPDATE chains SET build=? WHERE root=1", (str(bad),))
        self.run_once()
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.task(1)["status"], "blocked")
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        reason = next(e["reason"] for e in log if e["event"] == "blocked")
        self.assertIn("the chain's set cannot run", reason)
        self.assertNotIn("build-unchecked", [e["event"] for e in log])

    def test_prune_keeps_pending_and_running_finishes_and_their_waiting_reason(self):
        self.add("A")
        self.add("B")
        self.tasks("release", "1")
        self.tasks("release", "2")
        self.add("C")  # an open task held before its step
        self.tasks("release", "3")
        r = self.runner(wait_seconds=0)
        rid1 = r.runs.add_run(1, cwd=str(self.p.root), request="{}", build=str(self.p.set_path))
        r.runs.end_run(rid1, "ended", 0)
        r.mark_pending(rid1, 1, 0)
        reason = (f"chain #1 runs on release:0.0.0 but its branch needs tests api 5 (has 4): "
                  f"python _echo/client/echo.py tasks chain 1 build")
        r.runs.event("noise", 1)
        r.runs.event("waiting", 1, why=reason)
        prepare_wait = "no free slot: all 9 are taken"
        r.runs.event("waiting", 3, why=prepare_wait)
        rid2 = r.runs.add_run(2, cwd=str(self.p.root), request="{}", build=str(self.p.set_path))
        r.runs.end_run(rid2, "ended", 0, finish="running")
        old = "2000-01-01T00:00:00+00:00"
        self.sql("UPDATE runs SET started=?, ended=? WHERE id IN (?,?)", (old, old, rid1, rid2))
        self.sql("UPDATE runner_events SET time=?", (old,))
        r.runs.prune(0)
        self.assertEqual(r.runs.run(rid1)["finish"], "pending")
        self.assertEqual(r.runs.run(rid2)["finish"], "running")
        events = r.runs.events(1)
        self.assertEqual([e["why"] for e in events if e["event"] == "waiting"], [reason])
        self.assertNotIn("noise", [e["event"] for e in events])
        self.assertEqual(r.runs.latest_events([1], None)[1][0], "waiting")
        self.assertEqual([e["why"] for e in r.runs.events(3) if e["event"] == "waiting"], [prepare_wait])
        self.assertEqual(r.runs.latest_events([3], None)[3][0], "waiting")


class ClaimRecoveryPrepareTests(RunnerTestCase):
    """Claims, recovery and preparation: taking tasks, recovering client waits, and filters a prepare step may narrow."""

    tags = ("cpu-low", "disk-low")

    def test_spend_per_run_round_task_model_and_chain(self):
        self.add("A")
        self.add("B", "--dep", "1")
        self.add("C")
        self.tasks("release", "2")
        self.tasks("release", "3")
        self.run_once()
        self.assertIn("no spend recorded", self.echo("runner", "spend").stdout)  # the script backend tells none
        spent = lambda n, cost=None: json.dumps({"input": n, "output": 1, "reasoning": 0, "cache_read": 2,  # noqa: E731
                                                 "cache_write": 0, "messages": 1, "cost": cost})
        self.sql("UPDATE runs SET backend='claude', model='opus', spend=? WHERE task=1", (spent(10),))
        self.sql("UPDATE runs SET backend='opencode', model='flash', spend=? WHERE task=2", (spent(5, 0.5),))
        self.sql("UPDATE runs SET spend=? WHERE task=3", (json.dumps({"error": "boom"}),))
        self.sql("INSERT INTO runs (task, backend, model, started, state, spend) VALUES (1, 'claude', 'opus', "
                 "'2026-12-11T09:00:00+00:00', 'ended', ?)", (spent(20),))
        got = json.loads(self.echo("runner", "spend", "2", "--json").stdout)  # chain 2: tasks 1 and 2
        self.assertEqual([(r["task"], r["round"]) for r in got["runs"]], [(1, 1), (2, 1), (1, 2)])
        self.assertEqual((got["tasks"]["1"]["input"], got["tasks"]["1"]["runs"], got["tasks"]["1"]["cost"]),
                         (30, 2, None))
        self.assertEqual((got["models"]["flash"]["cost"], got["total"]["input"], got["total"]["cache_read"]),
                         (0.5, 35, 6))
        self.assertEqual([r["task"] for r in json.loads(self.echo("runner", "spend", "1", "--json").stdout)["runs"]],
                         [1, 1])  # not a chain's root: the task alone
        text = self.echo("runner", "spend").stdout
        self.assertIn("#3 round 1 run", text)
        self.assertIn("boom", text)
        self.assertIn("all: in 35 out 3 reasoning 0 cache read 6 write 0 $0.5000 (3 runs)", text)

    def test_runs_the_graph_in_order_on_the_chains_set(self):
        self.add("A")
        self.add("B", "--dep", "1")
        self.add("C")
        self.run_once()
        self.assertEqual(self.calls(), [])  # drafts are not in the pool
        self.assertIn("#1 #2", self.tasks("release", "2"))
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [1, 2])
        listed = json.loads(self.tasks("list", "--json"))
        self.assertEqual([t["status"] for t in listed], ["done", "done", "draft"])
        self.assertIn("You work on task #1", self.calls()[0]["prompt"])
        self.assertEqual(self.calls()[0]["job"], "task")  # the agent's hooks give a task session echo's index
        t = listed[0]
        self.assertNotEqual(t["fields"]["session"], self.calls()[0]["session"])
        self.assertEqual(self.sql("SELECT session FROM runs WHERE task=1")[0][0], t["fields"]["session"])
        self.assertEqual(t["sections"][0]["text"], "done by the fake agent")
        self.assertEqual(self.events(1), ["took", "started", "ended"])
        self.assertFalse(self.status()["alive"])
        builds = {r[0] for r in self.sql("SELECT build FROM runs")}
        self.assertEqual(len(builds), 1)  # the chain's set: the run, its agent and every child on it
        # the agents' client resolves the path it is given; the temporary folder may be a Windows short name (A~1)
        self.assertEqual({Path(c["build"]).resolve() for c in self.calls()}, {Path(b).resolve() for b in builds})

    def test_only_a_matching_instance_can_start(self):
        self.add("A", "--agent-tag", "local", "--agent-tag", "work", "--model-tag", "low")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.sql("SELECT backend, model FROM runs"), [("stand", "low")])
        self.assertEqual(self.task(1)["status"], "done")

    def test_no_candidate_releases_the_worker_and_retries(self):
        self.configure(threads=1, wait_seconds=1)
        self.add("A", "--agent-tag", "missing", "--model-tag", "low")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: "no_candidate" in self.events_now(1), "client refusal")
        self.assertFalse(self.calls())
        self.add("B")
        self.tasks("release", "2")
        self.wait(lambda: self.task(2)["status"] == "done", "other task")
        self.tasks("field", "1", "agent_tags", '["work"]')
        self.wait(lambda: self.task(1)["status"] == "done", "retry")
        self.stop(p)
        self.assertEqual([x["task"] for x in self.calls()], [2, 1])

    def test_a_task_held_by_a_full_instance_shows_the_instance_and_its_limit(self):
        # the busy wait has no release time: the runner asks again after wait_seconds, which must outlast the
        # CLI reads below on a loaded machine (a retry under way is a run, not the wait they read)
        self.configure(threads=2, poll_seconds=0.05, wait_seconds=60)
        settings = self.p.home / "settings.json"
        doc = json.loads(settings.read_text(encoding="utf-8"))
        doc["agents"]["instances"]["stand"]["max_parallel"] = 1
        settings.write_text(json.dumps(doc), encoding="utf-8")
        self.add("A", "--field", "mode=silent")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: len(self.calls()) == 1, "the first session")
        self.add("B")
        self.tasks("release", "2")
        self.wait(lambda: "waiting" in self.events_now(2), "the second task's wait")
        why = next(e["why"] for e in json.loads(self.echo("runner", "log", "--task", "2", "--json").stdout)
                   if e["event"] == "waiting")
        self.assertIn("busy: stand 1/1 (max_parallel)", why)
        self.assertIn("busy: stand 1/1 (max_parallel)", self.echo("tasks", "status").stdout)
        self.assertEqual(self.status()["waiting"]["2"], "busy: stand 1/1 (max_parallel)")
        self.assertIn("busy: stand 1/1 (max_parallel)", self.echo("runner", "status").stdout)
        self.tasks("move", "2", "dropped", "--reason", "no longer needed")
        self.assertNotIn("2", self.status()["waiting"])
        self.assertNotIn("busy: stand 1/1 (max_parallel)", self.echo("runner", "status").stdout)
        self.stop(p)

    def test_recovery_respects_each_client_deadline_and_preserves_preparation(self):
        r = self.runner(threads=2, wait_seconds=60)
        reset = datetime(2030, 1, 1, tzinfo=timezone.utc).timestamp()
        sid = "a" * 32
        for tid, state in enumerate(("no_candidate", "limited_wait"), 1):
            self.add(state)
            self.tasks("release", str(tid))
            r.store.move(tid, "work")
            previous = {"session": sid, "model": "medium", "backend": "stand"} if state == "limited_wait" else {}
            until = f"2030-01-01T00:00:0{tid}Z"
            filters = {"agent_tags": [], "model_tag": "medium"}
            request = {"task_filters": filters, "filters": filters, "message": "", "prepared": {}}
            log = r.logs / f"prior-{tid}.log"
            log.with_suffix(".prompt.md").write_text("saved input", encoding="utf-8")
            rid = r.runs.add_run(tid, log=str(log), request=json.dumps(request), **previous)
            r.runs.end_wait(rid, state, 1, until, state)
        with mock.patch.object(loop, "time") as clock, mock.patch.object(loop.client, "start") as start:
            start.return_value.pid = 123
            clock.time.return_value = reset
            r.recover()
            r.take()
            start.assert_not_called()
            clock.time.return_value = reset + 1
            r.take()
            self.assertEqual(start.call_count, 1)
            first = start.call_args.args[1]
            self.assertEqual((first["task"], first["session"], first["model_tag"]), (1, None, "medium"))
            self.assertIn("saved input", Path(first["prompt_file"]).read_text(encoding="utf-8"))
            clock.time.return_value = reset + 2
            r.take()
            self.assertEqual(start.call_count, 2)
            second = start.call_args.args[1]
            self.assertEqual((second["task"], second["session"], second["message"]), (2, sid, "limited_wait"))
            self.assertEqual(r.pending, [])

    def test_open_runs_recover_final_waits_but_a_start_record_is_interrupted(self):
        r = self.runner()
        until = "2099-01-01T00:00:00Z"
        for tid, outcome in enumerate(("no_candidate", "limited_wait", None), 1):
            self.pending_call(r, tid, outcome, until)
        recovered = self.runner()
        recovered.recover()
        for tid, state in enumerate(("no_candidate", "limited_wait"), 1):
            last = recovered.runs.last_run(tid)
            self.assertEqual(last["state"], state)
            self.assertEqual(recovered.runs.wait_info(last).free_at, until)
            self.assertTrue(recovered.resting(tid))
        self.assertEqual(recovered.runs.last_run(3)["state"], "interrupted")
        self.assertFalse(recovered.resting(3))
        self.assertEqual(dict(recovered.pending)[3], loop.MESSAGES["restarted"])

    def test_a_recovered_wait_for_a_busy_agent_does_not_sleep_until_another_ones_quota_date(self):
        r = self.runner(wait_seconds=60)
        until = "2099-01-01T00:00:00Z"
        for tid, why in enumerate(("limit: b until 18:33; busy: a 1/1 (max_parallel)", "limit until 18:33"), 1):
            self.pending_call(r, tid, "no_candidate", until)
            rid = r.runs.last_run(tid)["id"]
            path = r.logs / f"{rid}.client.jsonl"
            rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
            rows[-1]["why"] = why
            path.write_text("".join(json.dumps(x) + "\n" for x in rows), encoding="utf-8")
        self.runner().recover()  # ends the runs with their stored waits
        restarted = self.runner(wait_seconds=60)
        restarted.recover()
        far = datetime(2098, 1, 1, tzinfo=timezone.utc).timestamp()
        self.assertLess(restarted.deadlines[1], far)
        self.assertGreater(restarted.deadlines[2], far)

    def test_stop_after_the_client_response_keeps_the_wait(self):
        r = self.runner()
        until = "2099-01-01T00:00:00Z"
        for tid, outcome in enumerate(("no_candidate", "limited_wait"), 1):
            active = self.pending_call(r, tid, outcome, until)
            with mock.patch.object(loop.client, "cancel"):
                r.stop(active, "interrupted", "stopping")
            self.assertEqual(r.runs.last_run(tid)["state"], outcome)
        restarted = self.runner()
        restarted.recover()
        self.assertEqual(restarted.runs.waits(), {"1": until, "2": until})
        with mock.patch.object(loop.client, "start") as start:
            restarted.take()
            start.assert_not_called()

    def test_prepare_can_only_narrow_task_filters_before_the_client_starts(self):
        r = self.runner()
        for tid, answer in enumerate(({"model_tag": "high"}, {"agent_tags": ["local", "work"]},
                                      {"model_tag": "low"}, {"mechanical": True, "agent_tags": ["local"]}), 1):
            self.add("A", "--agent-tag", "work", "--model-tag", "high")
            self.tasks("release", str(tid))
            r.store.move(tid, "work")
            with mock.patch.object(r, "step", return_value=(0, json.dumps(answer))), \
                    mock.patch.object(loop.client, "start") as start:
                start.return_value.pid = 123
                r.launch(tid)
                if tid <= 2:
                    job = start.call_args.args[1]
                    self.assertEqual(job["model_tag"], "high")
                    self.assertEqual(job["agent_tags"], ["work"] if tid == 1 else ["work", "local"])
                else:
                    start.assert_not_called()
                    self.assertEqual(r.store.get(tid)["status"], "blocked")
                    self.assertIsNone(r.runs.last_run(tid))

    def test_only_a_confirmed_login_change_restarts_with_full_input_after_recovery(self):
        r = self.runner()
        sid = "a" * 32
        cwd = str(self.p.root / "checkout")
        Path(cwd).mkdir()
        branch = self.p.git("branch", "--show-current")
        filters = {"agent_tags": [], "model_tag": "medium"}
        message = "Fix the failed checkout test"
        for tid, reason in enumerate(("session_account_changed", None), 1):
            self.add("Finish the checkout")
            self.tasks("release", str(tid))
            r.store.move(tid, "work")
            r.store.field(tid, "session", sid)
            request = {"task_filters": filters, "filters": filters, "message": message}
            rid = r.runs.add_run(tid, session=sid, cwd=cwd, request=json.dumps(request))
            result = {"outcome": "no_candidate", "code": 1, "free_at": "2000-01-01T00:00:00Z",
                      "why": "session account changed or unavailable"}
            if reason:
                result["reason"] = reason
            r.complete(r.runs.run(rid), result)
            if reason:
                # The login is still different at the retry. Recover after the second refusal.
                with mock.patch.object(r, "step", return_value=(0, "")), mock.patch.object(loop.client, "start") as start:
                    start.return_value.pid = 123
                    r.take()
                check, = r.active.values()
                self.assertEqual((check.job["session"], check.job["message"]), (sid, message))
                check.output.write_text(json.dumps(dict(result, instance=None)), encoding="utf-8")
                r.finished(check, 1)

        restarted = self.runner(threads=2)
        restarted.recover()
        with mock.patch.object(restarted, "step", return_value=(0, "")), \
                mock.patch.object(loop.client, "start") as start:
            start.return_value.pid = 123
            restarted.take()
        jobs = {call.args[1]["task"]: call.args[1] for call in start.call_args_list}
        fresh = jobs[1]
        self.assertEqual(self.p.git("-C", fresh["cwd"], "branch", "--show-current"), branch)
        self.assertEqual(restarted.pending, [])
        self.assertEqual((fresh["session"], fresh["cwd"], fresh["message"]), (None, cwd, ""))
        prompt = Path(fresh["prompt_file"]).read_text(encoding="utf-8")
        self.assertIn("Finish the checkout", prompt)
        self.assertNotIn(sid, prompt)
        self.assertIn("Inspect the work already in the checkout", prompt)
        self.assertEqual(prompt.count(message), 1)
        self.assertIn("session-account-changed", self.events_now(1))
        self.assertEqual((jobs[2]["session"], jobs[2]["message"]), (sid, message))

    def test_returning_login_retries_the_original_session_after_a_wait_or_switch(self):
        for tid, switched in enumerate((False, True), 1):
            r = self.runner(wait_seconds=60)
            self.add("Finish checkout")
            self.tasks("release", str(tid))
            r.store.move(tid, "work")
            filters = {"agent_tags": [], "model_tag": "medium"}
            request = {"task_filters": filters, "filters": filters, "message": "Check the latest notes"}
            sid = str(tid) * 32
            rid = r.runs.add_run(tid, session=sid, request=json.dumps(request))
            result = {"outcome": "no_candidate", "code": 1}
            if switched:
                result["reason"] = "session_account_changed"
            r.complete(r.runs.run(rid), result)
            with mock.patch.object(r, "step", return_value=(0, "")), mock.patch.object(loop.client, "start") as start:
                start.return_value.pid = 123
                if not switched:
                    r.take()
                    start.assert_not_called()
                with mock.patch.object(loop.time, "time", return_value=time.time() + 61):
                    r.take()
                start.assert_called_once()
            job = start.call_args.args[1]
            self.assertEqual((job["session"], job["message"]), (sid, request["message"]))
            self.assertNotIn("session-account-changed", self.events_now(tid))

    def test_resume_keeps_tags_added_by_the_initial_prepare(self):
        r = self.runner()
        # A step supplying environment values runs again after restart.
        with mock.patch.object(r, "step", return_value=(0, '{"agent_tags":["local"],"env":{"KEY":"old"}}')):
            for tid, outcome in enumerate(("limited_wait", "no_candidate"), 1):
                self.pending_call(r, tid, outcome, "2000-01-01T00:00:00Z")
        restarted = self.runner(threads=2)
        restarted.recover()
        with mock.patch.object(restarted, "step", return_value=(0, '{"env":{"KEY":"fresh"}}')) as step, \
                mock.patch.object(loop.client, "start") as start:
            start.return_value.pid = 123
            restarted.take()
        self.assertEqual({c.args[0]["id"]: c.args[2]["resume"] for c in step.call_args_list}, {1: True, 2: False})
        jobs = {c.args[1]["task"]: c.args[1] for c in start.call_args_list}
        self.assertEqual(jobs[1]["session"], "a" * 32)
        self.assertIsNone(jobs[2]["session"])
        for job in jobs.values():
            self.assertEqual(job["agent_tags"], ["work", "local"])
            self.assertEqual(job["model_tag"], "high")
            self.assertEqual(job["env"]["KEY"], "fresh")

    def test_deadline_crossed_during_take_retries_exactly_once_on_the_next_pass(self):
        r = self.runner(threads=2)
        for tid, outcome in enumerate(("no_candidate", "limited_wait"), 1):
            active = self.pending_call(r, tid, outcome, "1970-01-01T00:00:10Z")
            r.finished(active, 1)
            with mock.patch.object(loop, "time") as clock, mock.patch.object(loop.client, "start") as start:
                start.return_value.pid = 123
                times = iter([9.99])
                clock.time.side_effect = lambda: next(times, 10.01)
                r.take()
                start.assert_not_called()
                self.assertEqual([task for task, _ in r.pending], [tid])
                r.pending.append(r.pending[0])  # a duplicate must not launch another session
                r.take()
                start.assert_called_once()
                self.assertEqual(start.call_args.args[1]["task"], tid)
                self.assertEqual(r.pending, [])

    def test_only_the_declared_mechanical_tag_can_replace_a_model_step(self):
        requested = {"model_tag": "high", "agent_tags": ["account"]}
        chosen = {"mechanical": True, "agent_tags": ["script"]}
        self.assertEqual(loop.prepared_filters(requested, chosen, "script"), {"agent_tags": ["script"]})
        for wrong in (dict(chosen, model_tag="high"), dict(chosen, agent_tags=["other"])):
            with self.assertRaisesRegex(loop.TaskError, "mechanical_tag"):
                loop.prepared_filters(requested, wrong, "script")

    def test_retagged_tasks_get_full_input_after_a_limit_and_restart(self):
        r = self.runner()
        for tid, (key, value) in enumerate((("model_tag", "medium"), ("agent_tags", ["other"])), 1):
            self.pending_call(r, tid, "limited_wait", "2000-01-01T00:00:00Z")
            r.store.field(tid, key, value)
        restarted = self.runner(threads=2)
        restarted.recover()
        with mock.patch.object(restarted, "step", return_value=(0, '{"input":"full task"}')) as step, \
                mock.patch.object(loop.client, "start") as start:
            start.return_value.pid = 123
            restarted.take()
        self.assertEqual([call.args[2]["resume"] for call in step.call_args_list], [False, False])
        jobs = {call.args[1]["task"]: call.args[1] for call in start.call_args_list}
        self.assertEqual(jobs[1]["model_tag"], "medium")
        self.assertEqual(jobs[2]["agent_tags"], ["other"])
        for job in jobs.values():
            self.assertIsNone(job["session"])
            self.assertIn("full task", Path(job["prompt_file"]).read_text(encoding="utf-8"))

    def test_a_missing_machine_registry_refuses_before_claiming_tasks(self):
        self.add("A")
        self.tasks("release", "1")
        (self.p.home / "settings.json").write_text("{}", encoding="utf-8")
        r = self.echo("runner", "start", "--once", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("agents.instances", r.stderr)
        self.assertIn("settings.json", r.stderr)
        self.assertIn("example", r.stderr)
        self.assertIn("runs_on", r.stderr)
        self.assertEqual(self.task(1)["status"], "open")

    def test_the_runner_leaves_a_backlog_item_alone(self):
        self.add("Old backlog item", "--label", "backlog")
        self.add("Real")
        self.sql("UPDATE tasks SET status='open' WHERE id=1")  # made open before the backlog existed
        self.tasks("release", "2")
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [2])
        self.assertEqual(self.task(1)["status"], "open")

    def test_long_prepare_keeps_the_heartbeat(self):
        self.slow_type()
        self.add("A", "--type", "slow", "--field", "hold=prepare")
        self.tasks("release", "1")
        p = self.bg("--once")
        self.wait(lambda: self.holding(), "the prepare to hold")
        self.assert_beats()
        self.assertIn("already running", self.echo("runner", "start", check=False).stderr)
        self.gate.touch()
        p.wait(timeout=RUN_SECONDS)
        self.assertEqual(self.task(1)["status"], "done")


class AgentFailureLimitRestartTests(RunnerTestCase):
    """Agent failure, limits and restart: network and usage-limit retries, stuck and unfinished sessions, cancellation and resuming."""

    tags = ("cpu-low", "disk-low")

    def test_no_agent_left_blocks(self):
        self.add("A", "--model-tag", "fail")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.task(1)["status"], "blocked")

    def test_usage_limit_waits_for_the_reset(self):
        self.add("A", "--field", "mode=limit")
        self.tasks("release", "1")
        began = time.time()
        self.run_once()
        self.assertEqual(self.task(1)["status"], "done")
        self.assertGreaterEqual(time.time() - began, 2)  # nothing started on the backend before its reset
        self.assertEqual(len(self.calls()), 2)
        self.assertIn("limited_wait", self.events(1))
        self.assertNotIn("blocked", self.events(1))
        first, second = self.calls()
        self.assertEqual(first["session"], second["resume"])
        self.assertIn("usage limit, which has reset now", second["prompt"])
        self.assertEqual([r[0] for r in self.sql("SELECT state FROM runs ORDER BY id")], ["limited_wait", "ended"])

    def test_network_error_retries_the_same_agent(self):
        self.add("A", "--field", "mode=net")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.task(1)["status"], "done")
        self.assertEqual([c["mode"] for c in self.calls()], ["net", "net"])
        self.assertIn("retry", self.events(1))
        self.assertNotIn("fallback", self.events(1))

    def test_network_error_blocks_after_retries(self):
        self.add("A", "--field", "mode=net-always")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(len(self.calls()), 4)  # the first run and three retries
        self.assertEqual(self.task(1)["status"], "blocked")
        self.assertNotIn("fallback", self.events(1))

    def test_usage_limit_shows_in_status(self):
        self.add("A", "--field", "mode=limit-hour")  # a reset no slow status call can outlast
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: "limited_wait" in self.events_now(1), "the limit")
        self.assertEqual(list(self.status()["limits"]), ["1"])
        self.assertIn("#1: waiting for an agent until", self.echo("runner", "status").stdout)
        self.assertEqual(self.task(1)["status"], "work")
        self.stop(p)

    def test_unfinished_three_times_blocks(self):
        self.add("A", "--field", "mode=lazy")
        self.tasks("release", "1")
        self.run_once()
        calls = self.calls()
        self.assertEqual(len(calls), 3)
        self.assertEqual({c["resume"] for c in calls[1:]}, {calls[0]["session"]})
        self.assertIn("still in work", calls[1]["prompt"])
        self.assertEqual(self.task(1)["status"], "blocked")

    def test_stuck_continues_then_blocks(self):
        self.configure(stuck_minutes=0.03)
        self.add("A", "--field", "mode=silent")
        self.tasks("release", "1")
        self.run_once()
        calls = self.calls()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["resume"], calls[0]["session"])
        prompt = calls[1]["prompt"]
        self.assertIn("Nothing happened in your session", prompt)
        self.assertIn("stopped after", prompt)
        self.assertIn("transcript does not show which command was still running", prompt)
        self.assertNotIn("The last command still running was", prompt)
        self.assertIn("Running it again as it is will hang again", prompt)
        self.assertIn("tests run --id ID", prompt)
        self.assertIn("test_timeout", prompt)
        self.assertEqual(self.task(1)["status"], "blocked")
        self.assertEqual(self.events(1).count("stuck"), 2)

    def test_resume_after_stuck_names_the_hung_command(self):
        self.add("A")
        self.tasks("release", "1")
        r = self.runner()
        r.store.move(1, "work")
        log = r.logs / "1.log"
        log.write_text("", encoding="utf-8")
        rid = r.runs.add_run(1, log=str(log), chat=str(log), session="a" * 32, backend="claude",
                             model="medium", request="{}")
        transcript = self.tmp / "native.jsonl"
        transcript.write_text("\n".join(json.dumps(row) for row in [
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "old", "name": "Bash", "input": {"command": "git status"}}]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "old", "content": "clean"}]}},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "now", "name": "Bash",
                 "input": {"command": "cargo test --release --all-targets"}}]}},
        ]) + "\n", encoding="utf-8")
        old = (datetime.now(timezone.utc) - timedelta(minutes=35)).timestamp()
        os.utime(transcript, (old, old))
        os.utime(log, (old, old))
        r.runs.update_run(rid, started=datetime.fromtimestamp(old, timezone.utc).isoformat(timespec="seconds"))
        proc = mock.Mock()
        proc.poll.return_value = None
        proc.returncode = 0
        active = loop.Active(rid, 1, proc, {"log": str(log)}, r.logs / "1.client.jsonl", {})
        r.active[rid] = active
        with mock.patch.object(loop.client, "activity", return_value=(str(transcript), None)), \
                mock.patch.object(loop.client, "cancel"):
            r.watch()
        prompt = dict(r.pending)[1]
        self.assertIn("no activity for 35 min", prompt)
        self.assertIn("stopped after 35 min", prompt)
        self.assertIn("The last command still running was:", prompt)
        self.assertIn("    cargo test --release --all-targets\n\nRunning it again as it is will hang again", prompt)
        self.assertIn("tests run --id ID", prompt)
        self.assertIn("test_timeout", prompt)

    def test_stuck_without_a_transcript_has_generic_text(self):
        self.configure(command_hours=0.5)
        self.add("A")
        self.tasks("release", "1")
        r = self.runner()
        r.store.move(1, "work")
        log = r.logs / "1.log"
        log.write_text("", encoding="utf-8")
        rid = r.runs.add_run(1, log=str(log), chat=str(log), session="a" * 32, backend="opencode",
                             model="medium", request="{}")
        since = (datetime.now(timezone.utc) - timedelta(minutes=45)).isoformat(timespec="seconds")
        started = (datetime.now(timezone.utc) - timedelta(minutes=60)).isoformat(timespec="seconds")
        r.runs.update_run(rid, started=started)
        proc = mock.Mock()
        proc.poll.return_value = None
        proc.returncode = 0
        r.active[rid] = loop.Active(rid, 1, proc, {"log": str(log)}, r.logs / "1.client.jsonl", {})
        with mock.patch.object(loop.client, "activity", return_value=(None, since)), \
                mock.patch.object(loop.client, "cancel"):
            r.watch()
        prompt = dict(r.pending)[1]
        self.assertIn("one command has run for", prompt)
        self.assertIn("stopped after 45 min", prompt)
        self.assertIn("transcript does not show which command was still running", prompt)
        self.assertNotIn("The last command still running was", prompt)
        self.assertIn("Running it again as it is will hang again", prompt)
        self.assertIn("tests run --id ID", prompt)
        self.assertIn("test_timeout", prompt)

    def test_pending_command_reads_claude_and_codex_transcripts(self):
        transcript = self.tmp / "codex.jsonl"
        transcript.write_text("\n".join(json.dumps(row) for row in [
            {"type": "response_item", "payload": {"type": "function_call", "name": "shell_command",
                                                  "arguments": json.dumps({"command": "pwd"}), "call_id": "old"}},
            {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "old",
                                                  "output": "/"}},
            {"type": "response_item", "payload": {
                "type": "local_shell_call", "call_id": "now",
                "action": {"type": "exec", "command": ["bash", "-lc", "cargo test"]}}},
        ]) + "\n", encoding="utf-8")
        self.assertEqual(loop.pending_command(transcript), "bash -lc cargo test")
        self.assertIsNone(loop.pending_command(self.tmp / "missing.jsonl"))
        transcript.write_text("\n".join(json.dumps(row) for row in [
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "read", "name": "Read", "input": {"file_path": "a"}}]}},
        ]) + "\n", encoding="utf-8")
        self.assertIsNone(loop.pending_command(transcript))

    def test_stuck_scans_the_active_turn_beyond_the_tail_window(self):
        self.configure(command_hours=0.5)
        self.add("A")
        self.tasks("release", "1")
        r = self.runner()
        r.store.move(1, "work")
        log = r.logs / "1.log"
        log.write_text("", encoding="utf-8")
        rid = r.runs.add_run(1, log=str(log), chat=str(log), session="a" * 32, backend="claude",
                             model="medium", request="{}")
        old = (datetime.now(timezone.utc) - timedelta(minutes=45)).isoformat(timespec="seconds")
        started = (datetime.now(timezone.utc) - timedelta(minutes=60)).isoformat(timespec="seconds")
        r.runs.update_run(rid, started=started)
        transcript = self.tmp / "big-native.jsonl"
        transcript.write_text("\n".join(json.dumps(row) for row in [
            {"type": "user", "timestamp": old, "message": {"role": "user", "content": "run the tests"}},
            {"type": "assistant", "timestamp": old, "message": {"content": [
                {"type": "tool_use", "id": "cargo", "name": "Bash",
                 "input": {"command": "cargo test --release"}}]}},
            {"type": "assistant", "timestamp": old, "message": {"content": [
                {"type": "tool_use", "id": "big", "name": "Bash",
                 "input": {"command": "cat log"}}]}},
            {"type": "user", "timestamp": old, "message": {"content": [
                {"type": "tool_result", "tool_use_id": "big", "content": "x" * 530000}]}},
        ]) + "\n", encoding="utf-8")
        proc = mock.Mock()
        proc.poll.return_value = None
        proc.returncode = 0
        r.active[rid] = loop.Active(rid, 1, proc, {"log": str(log)}, r.logs / "1.client.jsonl", {})
        with mock.patch.object(loop.client, "activity", return_value=(str(transcript), None)):
            stuck = r.stuck(r.active[rid])
        self.assertIsNotNone(stuck)
        self.assertEqual((stuck.command, stuck.last), ("cargo test --release", None))
        self.assertAlmostEqual(stuck.minutes, 45, delta=0.2)
        self.assertIn("stopped after 45 min", loop.stuck_message(stuck))
        self.assertIn("    cargo test --release\n\nRunning it again", loop.stuck_message(stuck))

    def test_pending_calls_follow_codex_process_session_across_polls(self):
        transcript = self.tmp / "process.jsonl"
        rows = [
            {"type": "response_item", "timestamp": "2026-01-01T00:00:00+00:00",
             "payload": {"type": "function_call", "name": "exec_command",
                         "arguments": json.dumps({"cmd": "cargo test --release"}), "call_id": "start"}},
            {"type": "response_item", "timestamp": "2026-01-01T00:00:01+00:00",
             "payload": {"type": "function_call_output", "call_id": "start",
                         "output": "Process running with session ID 12345\nwaiting"}},
        ]
        transcript.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
        self.assertEqual(loop.pending_command(transcript), "cargo test --release")
        self.assertTrue(loop.pending_calls(transcript)[0].background)
        rows.append({"type": "response_item", "timestamp": "2026-01-01T00:00:02+00:00",
                     "payload": {"type": "function_call", "name": "write_stdin",
                                 "arguments": json.dumps({"session_id": 12345, "chars": ""}), "call_id": "poll"}})
        transcript.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
        calls = loop.pending_calls(transcript)
        self.assertEqual([(c.key, c.command, c.timestamp, c.session) for c in calls],
                         [("poll", "cargo test --release", "2026-01-01T00:00:00+00:00", "12345")])
        rows.append({"type": "response_item", "timestamp": "2026-01-01T00:00:03+00:00",
                     "payload": {"type": "function_call_output", "call_id": "poll",
                                 "output": "Process running with session ID 12345\nstill working"}})
        transcript.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
        self.assertEqual(loop.pending_command(transcript), "cargo test --release")
        self.assertTrue(loop.pending_calls(transcript)[0].background)
        rows.append({"type": "response_item", "timestamp": "2026-01-01T00:00:04+00:00",
                     "payload": {"type": "function_call", "name": "write_stdin",
                                 "arguments": json.dumps({"session_id": 12345, "chars": ""}), "call_id": "poll2"}})
        rows.append({"type": "response_item", "timestamp": "2026-01-01T00:00:05+00:00",
                     "payload": {"type": "function_call_output", "call_id": "poll2",
                                 "output": "Process exited with code 0"}})
        transcript.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
        self.assertEqual(loop.pending_calls(transcript), [])
        self.assertIsNone(loop.pending_command(transcript))

    def test_pending_calls_keep_a_running_codex_process_for_inactivity(self):
        self.configure(stuck_minutes=10)
        self.add("A")
        self.tasks("release", "1")
        r = self.runner()
        r.store.move(1, "work")
        log = r.logs / "1.log"
        log.write_text("", encoding="utf-8")
        rid = r.runs.add_run(1, log=str(log), chat=str(log), session="a" * 32, backend="codex",
                             model="medium", request="{}")
        started = (datetime.now(timezone.utc) - timedelta(minutes=16)).isoformat(timespec="seconds")
        r.runs.update_run(rid, started=started)
        transcript = self.tmp / "process-stuck.jsonl"
        transcript.write_text("\n".join(json.dumps(row) for row in [
            {"type": "response_item", "timestamp": started,
             "payload": {"type": "function_call", "name": "exec_command",
                         "arguments": json.dumps({"cmd": "cargo test --release"}), "call_id": "start"}},
            {"type": "response_item", "timestamp": started,
             "payload": {"type": "function_call_output", "call_id": "start",
                         "output": "Process running with session ID 12345\nwaiting"}},
        ]) + "\n", encoding="utf-8")
        old = (datetime.now(timezone.utc) - timedelta(minutes=15)).timestamp()
        os.utime(transcript, (old, old))
        os.utime(log, (old, old))
        proc = mock.Mock()
        proc.poll.return_value = None
        proc.returncode = 0
        r.active[rid] = loop.Active(rid, 1, proc, {"log": str(log)}, r.logs / "1.client.jsonl", {})
        with mock.patch.object(loop.client, "activity", return_value=(str(transcript), None)):
            stuck = r.stuck(r.active[rid])
        self.assertIsNotNone(stuck)
        self.assertIn("no activity for 15 min", stuck.why)
        self.assertEqual((stuck.command, stuck.last), ("cargo test --release", None))
        self.assertIn("    cargo test --release", loop.stuck_message(stuck))

    def test_pending_calls_forget_a_running_codex_process_on_abort(self):
        transcript = self.tmp / "aborted-process.jsonl"
        transcript.write_text("\n".join(json.dumps(row) for row in [
            {"type": "response_item", "timestamp": "2026-01-01T00:00:00+00:00",
             "payload": {"type": "function_call", "name": "exec_command",
                         "arguments": json.dumps({"cmd": "cargo test"}), "call_id": "start"}},
            {"type": "response_item", "timestamp": "2026-01-01T00:00:01+00:00",
             "payload": {"type": "function_call_output", "call_id": "start",
                         "output": "Process running with session ID 12345"}},
            {"type": "event_msg", "timestamp": "2026-01-01T00:00:02+00:00",
             "payload": {"type": "turn_aborted"}},
        ]) + "\n", encoding="utf-8")
        self.assertEqual(loop.pending_calls(transcript), [])

    def test_codex_process_status_reads_only_the_header_and_exit_wins(self):
        transcript = self.tmp / "codex-status.jsonl"
        rows = [
            {"type": "response_item", "timestamp": "2026-01-01T00:00:00+00:00",
             "payload": {"type": "function_call", "name": "exec_command",
                         "arguments": json.dumps({"cmd": "cargo test --release"}), "call_id": "cargo"}},
            {"type": "response_item", "timestamp": "2026-01-01T00:00:01+00:00",
             "payload": {"type": "function_call_output", "call_id": "cargo",
                         "output": "Process running with session ID 12345\nOutput:\ncompiling"}},
            {"type": "response_item", "timestamp": "2026-01-01T00:00:02+00:00",
             "payload": {"type": "function_call", "name": "exec_command",
                         "arguments": json.dumps({"cmd": "git grep runner tests"}), "call_id": "grep"}},
            {"type": "response_item", "timestamp": "2026-01-01T00:00:03+00:00",
             "payload": {"type": "function_call_output", "call_id": "grep",
                         "output": "Process exited with code 0\nOutput:\nfixture Process running with session ID "
                                   "12345\nProcess exited with code 0"}},
        ]
        transcript.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
        self.assertEqual(loop.pending_command(transcript), "cargo test --release")
        self.assertEqual([(c.key, c.command, c.background) for c in loop.pending_calls(transcript)],
                         [("process:12345", "cargo test --release", True)])
        only_grep = [
            {"type": "response_item", "timestamp": "2026-01-01T00:00:02+00:00",
             "payload": {"type": "function_call", "name": "exec_command",
                         "arguments": json.dumps({"cmd": "git grep runner tests"}), "call_id": "grep"}},
            {"type": "response_item", "timestamp": "2026-01-01T00:00:03+00:00",
             "payload": {"type": "function_call_output", "call_id": "grep",
                         "output": "Process exited with code 0\nOutput:\nProcess running with session ID 12345"}},
        ]
        transcript.write_text("\n".join(json.dumps(row) for row in only_grep) + "\n", encoding="utf-8")
        self.assertEqual(loop.pending_calls(transcript), [])
        both = rows + [
            {"type": "response_item", "timestamp": "2026-01-01T00:00:04+00:00",
             "payload": {"type": "function_call", "name": "exec_command",
                         "arguments": json.dumps({"cmd": "echo"}), "call_id": "both"}},
            {"type": "response_item", "timestamp": "2026-01-01T00:00:05+00:00",
             "payload": {"type": "function_call_output", "call_id": "both",
                         "output": "Process exited with code 0\nProcess running with session ID 99999\nOutput:\n"}},
        ]
        transcript.write_text("\n".join(json.dumps(row) for row in both) + "\n", encoding="utf-8")
        self.assertNotIn("99999", str(loop.pending_calls(transcript)))

    def test_pending_calls_follow_claude_background_bash_and_task_output(self):
        transcript = self.tmp / "claude-background.jsonl"

        def write(rows):
            transcript.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")

        def call(key, name, args, timestamp="2026-01-01T00:00:00+00:00"):
            return {"type": "assistant", "timestamp": timestamp, "message": {"content": [
                {"type": "tool_use", "id": key, "name": name, "input": args}]}}

        def result(key, content, timestamp="2026-01-01T00:00:01+00:00"):
            return {"type": "user", "timestamp": timestamp, "message": {"content": [
                {"type": "tool_result", "tool_use_id": key, "content": content}]}}

        rows = [
            call("bash", "Bash", {"command": "cargo test --release", "run_in_background": True}),
            result("bash", "Command running in background with ID: b123abc. Output is being written to: /tmp/x"),
        ]
        write(rows)
        self.assertEqual(loop.pending_command(transcript), "cargo test --release")
        self.assertTrue(loop.pending_calls(transcript)[0].background)
        rows.append(call("wait1", "TaskOutput", {"task_id": "b123abc", "block": True},
                         timestamp="2026-01-01T00:00:02+00:00"))
        write(rows)
        calls = loop.pending_calls(transcript)
        self.assertEqual([(c.key, c.command, c.session, c.background) for c in calls],
                         [("wait1", "cargo test --release", "b123abc", False)])
        rows.append(result("wait1", "<retrieval_status>success</retrieval_status>\n<task_id>b123abc</task_id>\n"
                                    "<status>running</status>\n<output>compiling</output>",
                           timestamp="2026-01-01T00:00:03+00:00"))
        write(rows)
        self.assertEqual(loop.pending_command(transcript), "cargo test --release")
        self.assertTrue(loop.pending_calls(transcript)[0].background)
        rows.append(call("wait2", "TaskOutput", {"task_id": "b123abc", "block": True},
                         timestamp="2026-01-01T00:00:04+00:00"))
        rows.append(result("wait2", "<retrieval_status>success</retrieval_status>\n<task_id>b123abc</task_id>\n"
                                    "<status>completed</status>\n<exit_code>0</exit_code>",
                           timestamp="2026-01-01T00:00:05+00:00"))
        write(rows)
        self.assertEqual(loop.pending_calls(transcript), [])
        self.assertIsNone(loop.pending_command(transcript))

        cancelled = [
            call("bash", "Bash", {"command": "cargo test", "run_in_background": True}),
            result("bash", "Background task ID: b999"),
            call("wait", "TaskOutput", {"task_id": "b999"}),
            result("wait", "<status>cancelled</status>"),
        ]
        write(cancelled)
        self.assertEqual(loop.pending_calls(transcript), [])
        aborted = cancelled[:2] + [{"type": "event_msg", "payload": {"type": "turn_aborted"}}]
        write(aborted)
        self.assertEqual(loop.pending_calls(transcript), [])

    def test_claude_background_task_is_named_on_inactivity_stop(self):
        self.configure(stuck_minutes=10)
        self.add("A")
        self.tasks("release", "1")
        r = self.runner()
        r.store.move(1, "work")
        log = r.logs / "1.log"
        log.write_text("", encoding="utf-8")
        rid = r.runs.add_run(1, log=str(log), chat=str(log), session="a" * 32, backend="claude",
                             model="medium", request="{}")
        started = (datetime.now(timezone.utc) - timedelta(minutes=16)).isoformat(timespec="seconds")
        r.runs.update_run(rid, started=started)
        transcript = self.tmp / "claude-background-stuck.jsonl"
        transcript.write_text("\n".join(json.dumps(row) for row in [
            {"type": "assistant", "timestamp": started, "message": {"content": [
                {"type": "tool_use", "id": "bash", "name": "Bash",
                 "input": {"command": "cargo test --release", "run_in_background": True}}]}},
            {"type": "user", "timestamp": started, "message": {"content": [
                {"type": "tool_result", "tool_use_id": "bash",
                 "content": "Command running in background with ID: b123abc"}]}},
        ]) + "\n", encoding="utf-8")
        old = (datetime.now(timezone.utc) - timedelta(minutes=15)).timestamp()
        os.utime(transcript, (old, old))
        os.utime(log, (old, old))
        proc = mock.Mock()
        proc.poll.return_value = None
        proc.returncode = 0
        r.active[rid] = loop.Active(rid, 1, proc, {"log": str(log)}, r.logs / "1.client.jsonl", {})
        with mock.patch.object(loop.client, "activity", return_value=(str(transcript), None)):
            stuck = r.stuck(r.active[rid])
        self.assertIsNotNone(stuck)
        self.assertIn("no activity for 15 min", stuck.why)
        self.assertEqual((stuck.command, stuck.last), ("cargo test --release", None))

    def test_stuck_ignores_calls_and_fallback_before_the_run_started(self):
        self.configure(command_hours=0.5, stuck_minutes=10)
        self.add("A")
        self.tasks("release", "1")
        r = self.runner()
        r.store.move(1, "work")
        log = r.logs / "1.log"
        log.write_text("", encoding="utf-8")
        rid = r.runs.add_run(1, log=str(log), chat=str(log), session="a" * 32, backend="codex",
                             model="medium", request="{}")
        old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat(timespec="seconds")
        transcript = self.tmp / "previous-hang.jsonl"
        transcript.write_text("\n".join(json.dumps(row) for row in [
            {"type": "user", "timestamp": old, "message": {"role": "user", "content": "old turn"}},
            {"type": "assistant", "timestamp": old, "message": {"content": [
                {"type": "tool_use", "id": "cargo", "name": "Bash",
                 "input": {"command": "cargo test --release"}}]}},
        ]) + "\n", encoding="utf-8")
        proc = mock.Mock()
        proc.poll.return_value = None
        proc.returncode = 0
        r.active[rid] = loop.Active(rid, 1, proc, {"log": str(log)}, r.logs / "1.client.jsonl", {})
        with mock.patch.object(loop.client, "activity", return_value=(str(transcript), old)):
            self.assertIsNone(r.stuck(r.active[rid]))
        with mock.patch.object(loop.client, "activity", return_value=(None, old)):
            self.assertIsNone(r.stuck(r.active[rid]))

    def test_a_new_hang_after_a_resume_still_blocks_on_the_second_stuck(self):
        self.configure(command_hours=0.5)
        self.add("A")
        self.tasks("release", "1")
        r = self.runner()
        r.store.move(1, "work")
        log = r.logs / "1.log"
        log.write_text("", encoding="utf-8")
        transcript = self.tmp / "second-hang.jsonl"
        old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat(timespec="seconds")
        started = (datetime.now(timezone.utc) - timedelta(minutes=60)).isoformat(timespec="seconds")
        hung = (datetime.now(timezone.utc) - timedelta(minutes=45)).isoformat(timespec="seconds")

        def active(rid):
            proc = mock.Mock()
            proc.poll.return_value = None
            proc.returncode = 0
            r.active[rid] = loop.Active(rid, 1, proc, {"log": str(log)}, r.logs / f"{rid}.client.jsonl", {})

        rid1 = r.runs.add_run(1, log=str(log), chat=str(log), session="a" * 32, backend="claude",
                              model="medium", request="{}")
        r.runs.update_run(rid1, started=started)
        transcript.write_text("\n".join(json.dumps(row) for row in [
            {"type": "assistant", "timestamp": hung, "message": {"content": [
                {"type": "tool_use", "id": "first", "name": "Bash", "input": {"command": "cargo test"}}]}},
        ]) + "\n", encoding="utf-8")
        active(rid1)
        with mock.patch.object(loop.client, "activity", return_value=(str(transcript), None)), \
                mock.patch.object(loop.client, "cancel"):
            r.watch()
        self.assertEqual(self.task(1)["status"], "work")
        self.assertEqual(r.runs.recent(1, 2), ["stuck"])
        rid2 = r.runs.add_run(1, log=str(log), chat=str(log), session="a" * 32, backend="claude",
                              model="medium", request="{}")
        r.runs.update_run(rid2, started=started)
        transcript.write_text("\n".join(json.dumps(row) for row in [
            {"type": "user", "timestamp": old, "message": {"role": "user", "content": "old hang"}},
            {"type": "assistant", "timestamp": old, "message": {"content": [
                {"type": "tool_use", "id": "old", "name": "Bash", "input": {"command": "old command"}}]}},
            {"type": "user", "timestamp": started, "message": {"role": "user", "content": "resumed"}},
            {"type": "assistant", "timestamp": hung, "message": {"content": [
                {"type": "tool_use", "id": "new", "name": "Bash", "input": {"command": "new hung command"}}]}},
        ]) + "\n", encoding="utf-8")
        active(rid2)
        with mock.patch.object(loop.client, "activity", return_value=(str(transcript), old)), \
                mock.patch.object(loop.client, "cancel"):
            r.watch()
        self.assertEqual(self.task(1)["status"], "blocked")
        blocked = [e for e in r.runs.events(1) if e["event"] == "blocked"]
        self.assertTrue(blocked)
        self.assertIn("stuck twice", blocked[-1]["reason"])

    def test_pending_calls_discard_aborted_turns(self):
        transcript = self.tmp / "aborted.jsonl"
        transcript.write_text("\n".join(json.dumps(row) for row in [
            {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                  "content": [{"type": "input_text", "text": "first"}]}},
            {"type": "response_item", "payload": {"type": "function_call", "name": "exec_command",
                                                  "arguments": json.dumps({"cmd": "cargo test"}), "call_id": "old"}},
            {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                  "content": [{"type": "input_text", "text": "second"}]}},
            {"type": "response_item", "payload": {"type": "function_call", "name": "read_file",
                                                  "arguments": "{}", "call_id": "new"}},
        ]) + "\n", encoding="utf-8")
        self.assertIsNone(loop.pending_command(transcript))
        self.assertEqual([call.key for call in loop.pending_calls(transcript)], ["new"])

    def test_stuck_distinguishes_the_oldest_command_from_the_last_running(self):
        self.configure(command_hours=0.5)
        self.add("A")
        self.tasks("release", "1")
        r = self.runner()
        r.store.move(1, "work")
        log = r.logs / "1.log"
        log.write_text("", encoding="utf-8")
        rid = r.runs.add_run(1, log=str(log), chat=str(log), session="a" * 32, backend="claude",
                             model="medium", request="{}")
        old = (datetime.now(timezone.utc) - timedelta(minutes=45)).isoformat(timespec="seconds")
        started = (datetime.now(timezone.utc) - timedelta(minutes=60)).isoformat(timespec="seconds")
        r.runs.update_run(rid, started=started)
        fresh = datetime.now(timezone.utc).isoformat(timespec="seconds")
        transcript = self.tmp / "parallel.jsonl"
        transcript.write_text("\n".join(json.dumps(row) for row in [
            {"type": "assistant", "timestamp": old, "message": {"content": [
                {"type": "tool_use", "id": "slow", "name": "Bash",
                 "input": {"command": "cargo test --release"}}]}},
            {"type": "assistant", "timestamp": fresh, "message": {"content": [
                {"type": "tool_use", "id": "fast", "name": "Bash",
                 "input": {"command": "git status"}}]}},
        ]) + "\n", encoding="utf-8")
        proc = mock.Mock()
        proc.poll.return_value = None
        proc.returncode = 0
        r.active[rid] = loop.Active(rid, 1, proc, {"log": str(log)}, r.logs / "1.client.jsonl", {})
        with mock.patch.object(loop.client, "activity", return_value=(str(transcript), None)):
            stuck = r.stuck(r.active[rid])
        self.assertIsNotNone(stuck)
        self.assertEqual((stuck.command, stuck.last), ("cargo test --release", "git status"))
        message = loop.stuck_message(stuck)
        self.assertIn("The command that exceeded the limit was:\n\n    cargo test --release", message)
        self.assertIn("The last command still running was:\n\n    git status", message)
        self.assertIn("stopped after 45 min", message)

    def test_stuck_message_survives_restart_while_the_chain_is_suspended(self):
        self.configure(stuck_minutes=0.03)
        self.add("A", "--field", "mode=silent")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.calls(), "the agent to start")
        self.tasks("chain", "1", "suspend")
        self.wait(lambda: "stuck" in self.events_now(1), "the stuck stop")
        self.stop(p)
        self.bg("--once").wait(timeout=RUN_SECONDS)  # recovers while suspended, starts nothing
        self.assertEqual(len(self.calls()), 1)
        self.tasks("field", "1", "mode", "ok")
        self.tasks("chain", "1", "resume")
        self.bg("--once").wait(timeout=RUN_SECONDS)
        calls = self.calls()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["resume"], calls[0]["session"])
        self.assertIn("stopped after", calls[1]["prompt"])
        self.assertIn("will hang again", calls[1]["prompt"])
        self.assertNotIn("previous run stopped unfinished", calls[1]["prompt"])
        self.assertEqual(self.task(1)["status"], "done")

    def test_cancel_stops_the_agent(self):
        self.add("A", "--field", "mode=silent")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.calls(), "the agent to start")
        st = self.status()
        self.assertTrue(st["alive"])
        self.assertEqual([(r["task"], r["backend"]) for r in st["runs"]], [(1, "stand")])
        self.assertIn("already running", self.echo("runner", "start", check=False).stderr)
        self.tasks("move", "1", "dropped")
        self.wait(lambda: "cancelled" in self.events_now(1), "the cancel")
        self.stop(p)
        self.assertEqual(self.task(1)["status"], "dropped")

    def test_restart_continues_the_session(self):
        self.add("A", "--field", "mode=silent")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.calls(), "the agent to start")
        self.stop(p)
        self.tasks("field", "1", "mode", "ok")
        self.run_once()
        calls = self.calls()
        self.assertEqual(calls[1]["resume"], calls[0]["session"])
        self.assertIn("previous run stopped unfinished", calls[1]["prompt"])
        self.assertEqual(self.task(1)["status"], "done")

    def test_a_queued_session_gets_the_notes_set_after_its_run(self):
        self.add("A", "--field", "mode=silent")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.calls(), "the agent to start")
        self.stop(p)
        self.tasks("field", "1", "mode", "ok")
        self.tasks("section", "1", "dev merged", "Sync #9 merged dev into your branch.")  # its message predates it
        self.run_once()
        prompt = self.calls()[1]["prompt"]
        self.assertIn("previous run stopped unfinished", prompt)
        self.assertIn("## dev merged\nSync #9 merged dev into your branch.", prompt)

    def test_restart_reminds_a_task_whose_session_ended_unfinished(self):
        self.slow_type()
        self.add("A", "--type", "slow", "--field", "mode=lazy")  # its agent ends without moving the task
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.holding(), "the finish to start")
        self.echo("runner", "stop")  # the reminder would be made after the loop ended: it is lost with the runner
        self.gate.touch()
        p.wait(timeout=RUN_SECONDS)
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.task(1)["status"], "work")
        self.bg("--once").wait(timeout=RUN_SECONDS)  # the new runner reminds it, as it would without the restart
        self.assertEqual(len(self.calls()), 3)  # the three unfinished sessions in a row are counted across it
        self.assertEqual(self.task(1)["status"], "blocked")


class SuspendPriorityFinishProblemTests(RunnerTestCase):
    """Suspended chains, the weighted pick, background and recovered finishes, and reported failures."""

    tags = ("cpu-low", "disk-low")

    def test_type_step_repeats_the_task_it_checks(self):
        self.type_script("check", CHECK_TYPE)
        self.add("Work")
        self.add("Check", "--type", "check", "--dep", "1")
        self.tasks("release", "2")
        self.run_once()
        calls = self.calls()
        self.assertEqual([c["task"] for c in calls], [1, 2, 1, 2])
        self.assertEqual(calls[1]["prompt"].strip(), "Look at task 1.")
        self.assertEqual(calls[2]["resume"], calls[0]["session"])
        self.assertIn("Rename the handler.", calls[2]["prompt"])
        self.assertEqual([self.task(t)["status"] for t in (1, 2)], ["done", "done"])
        self.assertEqual(self.task(2)["fields"]["rounds"], 2)

    def test_finish_runs_in_the_background(self):
        self.slow_type()
        self.add("A", "--type", "slow")
        self.add("B", "--type", "slow")
        self.add("After A", "--dep", "1")
        self.tasks("release", "3")
        self.tasks("release", "2")
        p = self.bg("--once")
        self.wait(lambda: len(self.holding()) == 2, "two finishes running at once")
        self.assertEqual({h["task"] for h in self.holding()}, {1, 2})
        self.assert_beats()
        self.assertEqual(sorted(f["task"] for f in self.status()["finishing"]), [1, 2])
        self.add("Meanwhile")
        self.tasks("release", "4")
        self.wait(lambda: self.task(4)["status"] == "done", "a task to run while the finishes wait")
        self.assertNotIn(3, [c["task"] for c in self.calls()])  # its dependency's finish still runs
        self.assertIsNone(p.poll())  # --once waits for the finishes
        self.gate.touch()
        p.wait(timeout=RUN_SECONDS)
        self.assertEqual([self.task(t)["status"] for t in (1, 2, 3, 4)], ["done"] * 4)
        self.assertEqual([self.task(t)["fields"]["finished"] for t in (1, 2)], [1, 1])
        self.assertEqual(self.status()["finishing"], [])
        calls = [c["task"] for c in self.calls()]
        self.assertGreater(calls.index(3), calls.index(4))

    def test_a_task_without_tags_or_type_defaults_waits_open_until_corrected(self):
        self.add("A")
        self.tasks("release", "1")
        for key in ("model_tag", "agent_tags"):
            self.tasks("field", "1", key, "--remove")
        log = self.run_once()
        self.assertEqual((self.calls(), self.task(1)["status"]), ([], "open"))  # waiting, not blocked
        self.assertIn("waiting #1", log)
        texts = [x["text"] for x in self.problems()]
        self.assertEqual(len(texts), 1)
        self.assertIn("task #1: give --model-tag", texts[0])
        self.assertIn("--agent-tag", texts[0])
        self.run_once()  # a restart: the same problem is not added again
        self.assertEqual(len(self.problems()), 1)
        self.tasks("field", "1", "model_tag", "low")
        self.run_once()
        self.assertEqual((len(self.calls()), self.task(1)["status"]), (1, "done"))
        self.assertEqual(self.problems(), [])  # closed with the fix

    def test_a_higher_priority_is_picked_more_often_and_none_is_left_out(self):
        count = self.pick_counts([{"id": i, "fields": {"priority": p}} for i, p in enumerate((0, 4, -4, 10))], 20000)
        self.assertTrue(all(count.get(i, 0) > 0 for i in range(4)), count)  # nothing starves, -4 included
        self.assertGreater(count[1], 3 * count[0])  # 1.5 ** 4 = 5 times the default's weight
        self.assertGreater(count[0], 3 * count[2])  # and the default 5 times a -4
        self.assertAlmostEqual(count[3] / count[1], 1.5 ** 6, delta=1.5 ** 6 / 4)
        self.assertGreater(count[3], count[0] + count[1] + count[2])  # the highest is taken first in most picks

    def test_a_priority_does_not_fade_in_a_long_queue(self):
        # one p3 task among 30 p0 tasks: the level weighs 1.5 ** 3 against 1, whatever the number of tasks in it
        count = self.pick_counts([{"id": i, "fields": {"priority": 3 if i == 0 else 0}} for i in range(31)], 4000)
        self.assertAlmostEqual(count[0] / 4000, 3.375 / 4.375, delta=0.04)  # 77%, not 3.375 / 33.375 = 10%
        self.assertEqual(max(i for i in count), 1)  # of the p0 level the lowest id goes: 1; no other

    def test_equal_priorities_go_lowest_id_first(self):
        for fields in ({}, {"priority": 3}, {"priority": "high"}, {"priority": 11}):  # all equal to each other
            count = self.pick_counts([{"id": i, "fields": fields} for i in (4, 7, 9)], 200)
            self.assertEqual(count, {4: 200}, fields)

    def test_the_runner_takes_its_places_by_the_pick(self):
        # one place, two ready tasks (p0, p5), a held p10 task and a p10 task whose dependency is not done
        self.add("Plain")
        self.add("High", "--field", "priority=5")
        self.add("Held", "--field", "priority=10")
        self.add("Dep")
        self.add("Waits", "--field", "priority=10", "--dep", "4")
        for tid in "1235":
            self.tasks("release", tid)
        self.tasks("move", "4", "work")  # taken by someone: Waits has to wait for it
        self.tasks("chain", "3", "suspend")
        taken = []

        class Probe(loop.Runner):
            def launch(self, tid, message="", resume=False):
                taken.append(tid)
                return True

        api = self.p.api("runner")
        store = store_.Store(api, scoped=False)
        self.addCleanup(store.close)
        store.claim = lambda tid: True  # nothing changes: the same tasks are ready at every call
        r = Probe(api, store, {**api.settings, "threads": 1}, out=io.StringIO(), rng=random.Random(11))
        for _ in range(600):
            r.take()
        self.assertEqual(len(taken), 600)  # one place, one launch per call
        self.assertEqual(set(taken), {1, 2})  # not the held task, not the one waiting for its dependency
        self.assertGreater(taken.count(2), 3 * taken.count(1))  # 1.5 ** 5 = 7.6 times the weight; and 1 is still taken
        self.assertGreater(taken.count(1), 0)

    def test_suspended_chain_starts_nothing(self):
        self.add("A")
        self.add("B", "--dep", "1")
        self.add("C")
        self.tasks("release", "2")
        self.tasks("release", "3")
        self.tasks("chain", "1", "suspend")
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [3])
        self.assertEqual([self.task(t)["status"] for t in (1, 2, 3)], ["open", "open", "done"])
        self.assertEqual(self.status()["suspended"], {"2": [1, 2]})
        self.assertIn("chain #2 suspended", self.echo("runner", "status").stdout)
        self.tasks("chain", "2", "resume")
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [3, 1, 2])
        self.assertEqual([self.task(t)["status"] for t in (1, 2, 3)], ["done"] * 3)

    def test_running_task_finishes_its_step_then_the_chain_waits(self):
        self.slow_type()
        self.add("A", "--type", "slow")
        self.add("B", "--dep", "1")
        self.tasks("release", "2")
        p = self.bg()
        self.wait(lambda: self.holding(), "the finish of A to start")
        self.tasks("chain", "2", "suspend")
        self.gate.touch()
        self.wait(lambda: self.task(1)["fields"].get("finished") == 1 and not self.status()["finishing"],
                  "A's finish to end")
        time.sleep(1)  # five polls: B would be taken within one
        self.assertEqual([c["task"] for c in self.calls()], [1])
        self.assertEqual(self.task(2)["status"], "open")
        self.tasks("chain", "2", "resume")
        self.wait(lambda: self.task(2)["status"] == "done", "B to run after the resume")
        self.stop(p)

    def test_reminder_of_a_suspended_chain_waits_for_the_resume_even_after_a_restart(self):
        self.slow_type()
        self.add("A", "--type", "slow", "--field", "mode=lazy")  # its agent ends without moving the task
        self.tasks("release", "1")
        p = self.bg("--once")
        self.wait(lambda: self.holding(), "the finish to start")
        self.tasks("chain", "1", "suspend")
        self.gate.touch()
        p.wait(timeout=RUN_SECONDS)  # --once does not wait for a session that waits for the resume
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.task(1)["status"], "work")
        self.bg("--once").wait(timeout=RUN_SECONDS)  # a new runner: still suspended, nothing starts
        self.assertEqual(len(self.calls()), 1)
        self.tasks("chain", "1", "resume")
        self.bg("--once").wait(timeout=RUN_SECONDS)
        self.assertEqual(len(self.calls()), 3)  # reminded twice more, then three in a row
        self.assertEqual(self.task(1)["status"], "blocked")

    def test_stop_waits_for_the_finish(self):
        self.slow_type()
        self.add("A", "--type", "slow")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.holding(), "the finish to start")
        self.echo("runner", "stop")
        self.gate.touch()
        p.wait(timeout=RUN_SECONDS)
        self.assertEqual(self.task(1)["fields"]["finished"], 1)
        self.assertEqual(self.status()["finishing"], [])
        self.assertIn("ended", self.events(1))

    def test_finish_cut_by_a_dead_runner_runs_again(self):
        self.slow_type()
        self.add("A", "--type", "slow")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.holding(), "the finish to start")
        for pid in (self.status()["pid"], self.holding()[0]["pid"]):  # the runner and its finish
            subprocess.run(["taskkill", "/F", "/PID", str(pid)] if os.name == "nt" else ["kill", "-9", str(pid)],
                           capture_output=True)
        p.wait(timeout=RUN_SECONDS)
        self.sql("UPDATE runner SET heartbeat='2000-01-01T00:00:00+00:00'")  # a minute has passed: its place is free
        self.gate.touch()
        r = self.echo("runner", "start", "--once", timeout=RUN_SECONDS)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("recover-finish", self.events(1))
        self.assertEqual(self.task(1)["fields"]["finished"], 1)
        self.assertEqual(len(self.calls()), 1)  # the session is not run again
        self.assertEqual(self.status()["finishing"], [])

    def test_prepare_failure_of_the_project_s_own_type_blocks_with_no_echo_problem(self):
        self.type_script("bad", BAD_TYPE)
        self.add("A", "--type", "bad")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.task(1)["status"], "blocked")
        self.assertEqual(self.problems(), [])  # the project's own type

    def test_a_failed_step_of_a_unit_s_task_type_is_echos_problem(self):
        fake = unit_dir(self.tmp / "units", {
            "name": "fake", "description": "a unit with a task type.", "api": 1, "requires": {"tasks": ">=1"},
            "commands": {"step": "bad:step"},
            "contrib": {"tasks:types": [{"id": "bad", "value": {"type": "bad", "command": "step"}}]}},
            {"src/bad.py": "import sys\n\n\ndef step(api, argv):\n    sys.stdin.read()\n    print('boom')\n"
                           "    return 1\n"})
        self.make(extra=[fake])
        self.add("A", "--type", "bad")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.task(1)["status"], "blocked")
        got = self.problems("--echo")
        self.assertEqual([(x["source"], x["task"]) for x in got], [("runner", 1)])
        self.assertIn("prepare step fake:step failed (boom): boom", got[0]["text"])  # the first line shows
        self.assertEqual(got[0]["kind"], "step-failed:prepare:fake:step")

    def test_a_prepare_that_answers_block_blocks_the_task_with_no_echo_problem(self):
        fake = unit_dir(self.tmp / "units", {
            "name": "fake", "description": "a unit with a task type.", "api": 1, "requires": {"tasks": ">=1"},
            "commands": {"step": "gone:step"},
            "contrib": {"tasks:types": [{"id": "gone", "value": {"type": "gone", "command": "step"}}]}},
            {"src/gone.py": "import json, sys\n\n\ndef step(api, argv):\n    sys.stdin.read()\n"
                            "    print(json.dumps({'block': 'its checkout is gone: requeue it'}))\n    return 0\n"})
        self.make(extra=[fake])
        self.add("A", "--type", "gone")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.task(1)["status"], "blocked")
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        self.assertEqual(next(e["reason"] for e in log if e["event"] == "blocked"), "its checkout is gone: requeue it")
        self.assertEqual(self.problems("--echo"), [])  # the task's matter, not echo's failure

    def test_resume_past_the_cache_ttl_is_a_problem(self):
        self.add("A", "--field", "ttl=1m")
        chat = self.tmp / "chat.jsonl"
        chat.write_text("{}\n", encoding="utf-8")
        os.utime(chat, (time.time() - 120, time.time() - 120))
        r = self.runner()
        t = r.store.get(1)
        self.assertEqual((loop.ttl_of(t, {}, r.cfg), loop.ttl_of(t, {"ttl": "5m"}, r.cfg), loop.seconds("1h"),
                          loop.seconds("90s")), ("1m", "5m", 3600, 90))
        last = {"model": "high", "chat": str(chat), "log": None}
        r.check_ttl(t, {"ttl": "1h"}, last)  # within its TTL
        r.check_ttl(t, {}, last)  # 2 min after, TTL 1 min
        r.check_ttl(t, {}, {**last, "model": None})  # no cache: no problem
        got = self.problems()
        self.assertEqual([(x["source"], x["task"], x["echo"], x["kind"]) for x in got],
                         [("runner", 1, 1, "ttl-missed")])  # echo's own, and named: one report title for all
        self.assertIn("past its cache TTL 1m", got[0]["text"])
        self.assertIn("ttl-missed", self.events_now(1))

    def test_live_gives_runs_waits_and_limits_and_a_slot_note(self):
        self.add("A")
        self.add("B", "--dep", "1")
        self.tasks("release", "2")
        self.tasks("chain", "2", "suspend")
        api = self.p.api("runner")
        live = module("runner.live")
        self.assertEqual(live.snapshot(api, {"ids": [1]})["alive"], False)
        self.assertEqual(live.slot_note(api, {"slot": 1, "task": "t1", "branch": "b"}), "held by suspended chain #2")
        self.assertIsNone(live.slot_note(api, {"slot": 1, "task": "release", "branch": "b"}))
        self.tasks("chain", "2", "resume")
        self.assertIsNone(live.slot_note(api, {"slot": 1, "task": "1", "branch": "b"}))

    def test_bg_cleanup_kills_the_runner_and_its_fake_finish_child(self):
        self.slow_type()
        self.add("A", "--type", "slow")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.holding(), "the finish to start")
        runner, child = self.status()["pid"], self.holding()[0]["pid"]
        self.assertIsNotNone(loop.client.process.birth(runner))
        self.assertIsNotNone(loop.client.process.birth(child))
        self.doCleanups()  # the bg cleanup, before the project is removed
        self.assertIsNotNone(p.poll())
        self.assertIsNone(loop.client.process.birth(runner))
        self.wait(lambda: loop.client.process.birth(child) is None, "the fake finish child to be gone", seconds=10)

    def test_bg_cleanup_kills_the_fake_finish_child_after_its_runner_died(self):
        self.slow_type()
        self.add("A", "--type", "slow")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.holding(), "the finish to start")
        child = self.holding()[0]["pid"]
        p.kill()  # the runner alone dies; its finish still waits at the closed gate
        p.wait()
        self.assertFalse(self.gate.exists())
        self.assertIsNotNone(loop.client.process.birth(child))
        self.doCleanups()
        self.wait(lambda: loop.client.process.birth(child) is None, "the fake finish child to be gone", seconds=10)

    def test_bg_cleanup_stops_a_finish_that_had_not_logged_its_pid(self):
        self.finish_start_delay = 0.5
        self.slow_type()
        self.add("A", "--type", "slow")
        self.tasks("release", "1")
        p = self.bg()
        if os.name != "nt":  # the adapter's process group kills it when a run runs out of budget
            self.assertEqual(os.getpgid(p.pid), os.getpgid(0))
        self.wait(lambda: "finishing" in self.events_now(1), "the finishing event")
        p.kill()
        p.wait()
        self.assertEqual(self.holding(), [])  # the runner died before the local step logged its pid
        self.kill_tree(p)
        held = self.holding()
        self.assertEqual(len(held), 1)
        self.assertIsNone(loop.client.process.birth(held[0]["pid"]))
        self.assertEqual([a["run"] for a in self._acks()], [held[0]["run"]])

    def test_bg_cleanup_stops_a_prepare_that_had_not_logged_its_pid(self):
        self.finish_start_delay = 1
        self.slow_type()
        self.add("A", "--type", "slow", "--field", "hold=prepare")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.started(), "the prepare step to start")
        self.assertEqual(self.holding(), [])  # the runner dies before the prepare step logs itself
        pid = self.started()[0]["pid"]
        p.kill()
        p.wait()
        self.kill_tree(p)
        self.assertEqual([h["pid"] for h in self.holding()], [pid])
        self.assertIsNone(loop.client.process.birth(pid))
        self.assertEqual([a["pid"] for a in self._acks()], [pid])

    def test_the_slow_fake_exits_by_itself_past_its_deadline(self):
        self.finish_deadline = 0.5
        self.slow_type()
        payload = json.dumps({"task": {"id": 1, "type": "slow", "fields": {}}})
        began = time.monotonic()
        r = self.echo("local", "step", "finish", check=False, input=payload, timeout=10)
        elapsed = time.monotonic() - began
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        self.assertIn("FINISH_GATE did not open in 0.5s", r.stdout + r.stderr)
        self.assertGreaterEqual(elapsed, 0.4)
        self.assertFalse(self.gate.exists())
        held = self.holding()
        self.assertEqual(len(held), 1)
        self.assertIsNone(loop.client.process.birth(held[0]["pid"]))


class HandInTests(RunnerProject, TestCase):
    """Done only after the finish of a hand-in; a stop never loses one; survivors of a run are killed."""

    tags = ("cpu-low", "disk-low")

    def test_a_hand_in_stays_in_work_until_its_finish_passes(self):
        self.slow_type(hand_in=True)
        self.add("A", "--type", "slow")
        self.add("After A", "--dep", "1")
        self.tasks("release", "2")
        p = self.bg("--once")
        self.wait(lambda: self.holding(), "the finish to start")
        a = self.task(1)
        self.assertEqual(a["status"], "work")
        self.assertEqual(a["handed_in"]["run"], self.status()["finishing"][0]["run"])
        self.assertIn("handed in: run", self.tasks("show", "1"))
        self.assertIn("[handed in]", self.tasks("list"))
        self.assertEqual([c["task"] for c in self.calls()], [1])  # its dependent waits for the finish to pass
        self.gate.touch()
        p.wait(timeout=RUN_SECONDS)
        self.assertEqual([self.task(t)["status"] for t in (1, 2)], ["done", "done"])
        self.assertIsNone(self.task(1)["handed_in"])
        events = self.events(1)
        self.assertLess(events.index("handed-in"), events.index("finishing"))
        self.assertLess(events.index("finishing"), events.index("done"))
        self.assertIn("handed_in", [e["event"] for e in json.loads(self.tasks("log", "1", "--json"))])

    def test_a_section_opening_at_done_opens_at_the_hand_in(self):
        """A workflow's wishes: opened at done, the finish sends the handed-in task back to read them."""
        self.type_script("wishes", WISHES_TYPE, hand_in=True)
        self.add("A", "--type", "wishes")
        self.tasks("section", "1", "test wishes", "Cover the empty list.", "--opens-at", "done")
        self.tasks("release", "1")
        self.run_once()
        calls = self.calls()
        self.assertEqual(len(calls), 2)
        self.assertNotIn("Cover the empty list.", calls[0]["prompt"])
        self.assertIn("## test wishes\nCover the empty list.", calls[1]["prompt"])
        self.assertEqual(self.task(1)["status"], "done")

    def test_repeat_uses_the_echo_session_even_without_the_run_log(self):
        self.type_script("full", FULL_TYPE)
        self.add("A", "--type", "full")
        self.tasks("release", "1")
        self.run_once()
        (chat,) = self.sql("SELECT chat FROM runs WHERE task=1")[0]
        Path(chat).unlink()
        self.tasks("section", "1", "notes", "Rename the handler.")
        self.tasks("move", "1", "repeat")
        self.run_once()
        first, again = self.calls()
        self.assertEqual(again["resume"], first["session"])
        self.assertNotIn("THE WHOLE INPUT", again["prompt"])
        self.assertIn("Rename the handler.", again["prompt"])  # the note it came back for, before the input

    def test_a_failed_finish_of_a_hand_in_blocks_it_never_done(self):
        self.type_script("failing", FAILING_TYPE, hand_in=True)
        self.add("A", "--type", "failing")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.task(1)["status"], "blocked")
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        self.assertIn("handed in, but its finish failed: the finish broke",
                      next(e["reason"] for e in log if e["event"] == "blocked"))
        self.assertNotIn("done", self.events(1))
        got = self.problems()
        self.assertEqual([(x["source"], x["task"], x["echo"]) for x in got], [("runner", 1, 0)])  # the project's type
        self.assertIn("task #1 was handed in, but its finish failed; it is blocked: the finish broke", got[0]["text"])

    def test_a_type_without_hand_in_keeps_the_old_order(self):
        """Its finish runs on a task at done: a finish gated on done still does its work."""
        self.type_script("gated", GATED_TYPE)
        self.add("A", "--type", "gated")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.task(1)["status"], "done")
        self.assertEqual(self.task(1)["fields"]["finished"], 1)
        self.assertNotIn("handed-in", self.events(1))
        self.assertNotIn("handed_in", [e["event"] for e in json.loads(self.tasks("log", "1", "--json"))])

    def test_a_lingering_agent_is_stopped_after_its_hand_in_and_the_finish_runs(self):
        self.configure(handin_seconds=0.3)
        self.type_script("plain", PLAIN_TYPE, hand_in=True)
        self.add("A", "--type", "plain", "--field", "mode=linger")
        self.tasks("release", "1")
        self.run_once()  # its agent would sleep 10 minutes
        self.assertEqual(self.task(1)["status"], "done")
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual([e for e in self.events(1) if e in ("handed-in", "agent-failed", "done")],
                         ["handed-in", "done"])

    def test_a_hand_in_cut_by_a_stop_finishes_on_the_next_start(self):
        self.slow_type(hand_in=True)
        self.gate.touch()
        self.add("A", "--type", "slow", "--field", "mode=linger")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.task(1)["handed_in"], "the hand-in")
        self.stop(p)  # its agent lingers: killed, its run interrupted before any finish
        self.assertEqual(self.task(1)["status"], "work")
        self.assertNotIn("finishing", self.events(1))
        self.bg("--once").wait(timeout=RUN_SECONDS)
        self.assertIn("recover-handin", self.events(1))
        self.assertEqual(self.task(1)["status"], "done")
        self.assertEqual(self.task(1)["fields"]["finished"], 1)
        self.assertEqual(len(self.calls()), 1)  # no session again: the work was handed in

    def open_run(self, tid: int, session: str, model: str = "m") -> int:
        """A run left open by a runner that died."""
        self.echo("runner", "status")
        self.sql("INSERT INTO runs (task, backend, model, session, started, state) VALUES "
                 "(?, 'script', ?, ?, '2026-01-01T00:00:00+00:00', 'running')", (tid, model, session))
        return self.sql("SELECT MAX(id) FROM runs")[0][0]

    def test_a_move_after_its_runner_died_is_a_hand_in_finished_on_the_next_start(self):
        self.type_script("plain", PLAIN_TYPE, hand_in=True)
        self.add("A", "--type", "plain")
        self.tasks("release", "1")
        self.tasks("move", "1", "work")
        rid = self.open_run(1, "ses_echo" + os.urandom(8).hex())
        r = self.echo("tasks", "move", "1", "done", env={"ECHO_TASK_SCOPE": "1", "ECHO_TASK_RUN": str(rid)})
        self.assertIn("handed in", r.stdout)
        self.assertEqual(self.task(1)["status"], "work")
        self.assertEqual(self.task(1)["handed_in"]["run"], rid)
        self.run_once()
        self.assertIn("recover-handin", self.events(1))
        self.assertEqual(self.task(1)["status"], "done")
        self.assertIsNone(self.task(1)["handed_in"])
        self.assertEqual(self.calls(), [])  # no session again: the work was handed in

    def test_a_hand_in_whose_runs_were_pruned_is_blocked_on_start(self):
        self.add("A")
        self.tasks("release", "1")
        self.tasks("move", "1", "work")
        self.echo("runner", "status")
        self.sql("INSERT INTO handins VALUES (1, 41, '2026-01-01T00:00:00+00:00')")  # its run is gone (log_days)
        self.run_once()
        self.assertEqual(self.task(1)["status"], "blocked")
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        self.assertIn("its run 41 is gone", next(e["reason"] for e in log if e["event"] == "blocked"))
        self.assertEqual(self.calls(), [])

    def test_stop_kills_an_agent_process_that_left_its_tree_by_its_session(self):
        self.add("A", "--field", "mode=orphan")
        self.tasks("release", "1")
        p = self.bg()
        mark = Path(str(self.agent_log) + ".orphan")
        self.wait(mark.exists, "the agent's process outside its tree")
        orphan = int(mark.read_text())
        self.addCleanup(lambda: self.alive(orphan) and os.kill(orphan, 9))
        self.assertTrue(self.alive(orphan))
        self.stop(p)
        self.wait(lambda: not self.alive(orphan), "the process of the session to be killed", seconds=10)

    def test_the_agent_of_a_stopped_run_changes_nothing(self):
        """`runner stop` interrupted a run; its agent survived and tries to move the task to done."""
        self.add("A", "--field", "mode=silent")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.calls(), "the agent to start")
        rid = self.status()["runs"][0]["run"]
        self.stop(p)
        self.assertIn("interrupted", self.events(1))
        for args in (("move", "1", "done"), ("section", "1", "result", "late"), ("backlog", "late idea")):
            r = self.echo("tasks", *args, check=False, env={"ECHO_TASK_SCOPE": "1", "ECHO_TASK_RUN": str(rid)})
            self.assertNotEqual(r.returncode, 0, args)
            self.assertIn(f"run {rid} of task 1 is over", r.stderr)
        self.assertEqual(self.task(1)["status"], "work")
        self.assertIsNone(self.task(1)["handed_in"])
        self.tasks("move", "1", "done")  # a person, no run: moved as asked
        self.assertEqual(self.task(1)["status"], "done")

    def test_dead_runner_stops_the_client_tree_without_matching_unrelated_commands(self):
        self.add("A", "--field", "mode=orphan")
        self.tasks("release", "1")
        p = self.bg()
        mark = Path(str(self.agent_log) + ".orphan")
        self.wait(mark.exists, "agent descendant")
        child = int(mark.read_text())
        self.addCleanup(lambda: self.alive(child) and os.kill(child, 9))
        reader = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)",
                                   "--session", self.calls()[0]["session"]])
        self.addCleanup(lambda: reader.poll() is None and (reader.kill(), reader.wait()))
        # The guard and the broker observe the same parent independently.
        # Neither may still hold this checkout when testkit removes it.
        (guard,), = self.sql("SELECT pid FROM runs WHERE task=1")
        services = [json.loads(data) for data, in self.sql(
            "SELECT data FROM runner_events WHERE event='service-started'")]
        broker, = [s["pid"] for s in services if s["name"] == "runner:broker"]
        p.kill()
        p.wait()
        self.wait(lambda: not self.alive(child), "supervisor cleanup", seconds=10)
        self.wait(lambda: loop.client.process.birth(guard) is None, "client guard exit", seconds=10)
        self.wait(lambda: loop.client.process.birth(broker) is None, "broker exit", seconds=10)
        self.assertIsNone(reader.poll())


class ExclusionProcessTests(RunnerProject, TestCase):
    def test_a_task_waits_for_a_key_held_until_the_holder_s_finish_ends(self):
        self.slow_type()
        self.add("A", "--type", "slow", "--field", "exclusive=db")
        self.add("B", "--field", "exclusive=db")
        self.tasks("release", "1")
        self.tasks("release", "2")
        p = self.bg()
        self.wait(lambda: self.holding(), "the finish of A to start")
        self.assertEqual(self.task(1)["status"], "done")  # done by its agent; its finish still runs
        self.wait(lambda: "excluded" in self.events_now(2), "B to be held back")
        self.assertIn("waits for db held by #1", self.tasks("show", "2"))
        self.assertEqual(self.status()["exclusive"][0]["waiting"], [2])
        self.assertEqual([c["task"] for c in self.calls()], [1])
        self.gate.touch()
        self.wait(lambda: self.task(2)["status"] == "done", "B to run once A's finish ended")
        self.assertEqual([c["task"] for c in self.calls()], [1, 2])
        self.stop(p)


class ServicesTests(RunnerProject, TestCase):
    """runner:services: the runner starts a unit's long process, starts it again a minute after it ended, stops it."""

    tags = ("cpu-low", "disk-low")

    def test_started_restarted_after_a_minute_and_stopped(self):
        self.services = {"long": {"command": "svc", "args": ["wait"]},
                         "gentle": {"command": "svc", "args": ["gentle"], "stop": "stdin"},
                         "short": {"command": "svc", "args": ["go"]}}
        self.write_local()
        services = module("runner.services")
        logs = self.tmp / "logs"
        logs.mkdir()
        events = []
        s = services.Services(self.p.api("runner"), logs, lambda kind, **f: events.append((kind, f.get("name"))))
        self.addCleanup(s.stop)
        s.check()
        self.assertEqual(sorted(events), [("service-started", name) for name in
                                          ("local:gentle", "local:long", "local:short", "runner:broker")])
        broker = s.items["runner:broker"].proc
        s.items["local:short"].proc.wait(RUN_SECONDS)
        self.assertIsNone(broker.poll(), (logs / "service-runner-broker.log").read_text(encoding="utf-8"))
        events.clear()
        s.check()
        self.assertEqual(events, [("service-ended", "local:short")])  # not again within a minute
        s.items["local:short"].began -= services.RESTART_SECONDS
        s.check()
        self.assertEqual(events[-1], ("service-started", "local:short"))
        s.items["local:short"].proc.wait(RUN_SECONDS)
        began = time.monotonic()
        s.stop()
        self.assertLess(time.monotonic() - began, services.GRACE_SECONDS)  # no waiting out the grace
        self.assertIsNotNone(broker.poll())
        self.assertIsNone(s.items["local:long"].proc)
        self.assertIsNone(s.items["local:gentle"].proc)
        self.assertIn(("service-stopped", "local:long"), events)
        self.assertIn(("service-stopped", "local:gentle"), events)
        # only the service that opted in got the stdin stop, and it answered it
        self.assertIn("stdin none", (logs / "service-local-long.log").read_text(encoding="utf-8"))
        self.assertIn("bye", (logs / "service-local-gentle.log").read_text(encoding="utf-8"))
        self.assertEqual((logs / "service-local-short.log").read_text(encoding="utf-8"), "up go\nup go\n")
