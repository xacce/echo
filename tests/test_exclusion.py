"""Exclusion keys (docs/design/exclusion.md): the store's holders and the runner's `take()`, in process, and the CLI."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from echo_lib.install import install
from tests.helpers import git

SOURCE = Path(__file__).resolve().parent.parent
TIERS = {t: {"agent": "script", "model": "agent.py"} for t in ("junior", "middle", "senior")}


class ExclusionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):  # one install for every test, copied into each test's folder; its scripts imported here
        cls.template = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.template.cleanup)
        repo = Path(cls.template.name).resolve() / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        install(SOURCE, repo, ["runner"])
        (repo / "_echo/config.json").write_text(json.dumps({"tiers": TIERS}), encoding="utf-8")
        cls.installed = repo
        sys.path.insert(0, str(repo / "_echo/scripts"))
        cls.addClassCleanup(sys.path.remove, str(repo / "_echo/scripts"))
        from runner_lib.loop import Runner
        from tasks_lib.store import Store

        class Probe(Runner):
            """Launches nothing: a launch is a run in the runner's table and the `started` event, as the runner's."""

            def launch(self, tid, message="", resume=False):
                rid = self.db.add_run(tid, backend="script", model="agent.py", cwd=str(self.root))
                self.store.mark_started(tid, rid)
                self.taken.append(tid)
                return True

        cls.Store, cls.Probe = Store, Probe

    def setUp(self):
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for k in ("ECHO_ROOT", "ECHO_TASK_SCOPE"):
            os.environ.pop(k, None)
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "repo"
        shutil.copytree(self.installed, self.repo)
        self.store = None

    def open_store(self):
        if self.store:
            self.store.db.close()
        self.store = self.Store(self.repo)
        self.addCleanup(self.store.db.close)
        return self.store

    def runner(self, threads=3):
        r = self.Probe(self.repo, self.open_store(), {"threads": threads}, out=open(os.devnull, "w"))
        self.addCleanup(r.out.close)
        r.taken = []
        return r

    def add(self, title, type_="task", deps=(), **fields) -> int:
        s = self.store or self.open_store()
        tid = s.add(title, type_, deps=deps, fields={"tier": "middle", **fields})
        return tid

    def release(self, tid):
        s = self.store
        for t in s.release_order(tid):
            s.move(t, "open")
        s.released(tid, "static")

    def done(self, r, tid):
        """The task's session ended and it moved itself to done."""
        for run in r.db.open_runs():
            if run["task"] == tid:
                r.db.end_run(run["id"], "ended", 0)
        if r.store.get(tid)["status"] != "done":
            r.store.move(tid, "done")

    def waits(self, tid):
        w = self.store.exclusion().waits(tid)
        return w and w["text"]

    def cli(self, *args, check=True, scope=None) -> subprocess.CompletedProcess:
        e = {**os.environ}
        if scope is not None:
            e["ECHO_TASK_SCOPE"] = str(scope)
        r = subprocess.run([sys.executable, "_echo/echo.py", "run", "tasks", *args], cwd=self.repo,
                           capture_output=True, text=True, encoding="utf-8", env=e, timeout=120)
        if check and r.returncode != 0:
            self.fail(f"{args}: {r.stdout}{r.stderr}")
        return r

    # --- the runner's take() ---

    def test_a_free_key_goes_to_the_highest_priority_then_the_lowest_id(self):
        a = self.add("A", exclusive="db")
        b = self.add("B", exclusive=["db"])
        c = self.add("C", exclusive="db", priority=3)
        free = self.add("Free")
        for t in (a, b, c, free):
            self.release(t)
        self.assertEqual(self.waits(a), f"waits for db: #{c} goes first (higher priority or lower id)")
        self.assertIsNone(self.waits(c))
        r = self.runner()
        r.take()
        self.assertEqual(sorted(r.taken), sorted([c, free]))  # three places, but one key
        self.assertEqual(self.waits(a), f"waits for db held by #{c}")
        r.take()
        self.assertEqual(sorted(r.taken), sorted([c, free]))  # a step taken again: nothing changes
        self.done(r, c)
        r.take()
        self.assertEqual(r.taken[-1], a)  # the lower id of the two left
        self.assertEqual(self.waits(b), f"waits for db held by #{a}")
        self.done(r, a)
        r.take()
        self.assertEqual(r.taken[-1], b)
        events = [json.loads(d)["why"] for d, in sqlite3.connect(self.repo / "_echo/tasks/tasks.db").execute(
            "SELECT data FROM runner_events WHERE task=? AND event='excluded' ORDER BY id", (b,))]
        self.assertEqual(events[-2:], [f"waits for db held by #{c}", f"waits for db held by #{a}"])
        self.assertEqual(len(events), len(set(events)))  # once per reason (first `#C goes first`, if B came before C)

    def test_a_type_s_keys_hold_through_repeat_and_blocked_until_dropped_and_across_a_restart(self):
        (self.repo / "_echo/scripts/tasks.d/deploy.json").write_text(
            json.dumps({"exclusive": {"deploy": ["target"]}}), encoding="utf-8")
        a = self.add("A", "deploy")
        b = self.add("B", "deploy")
        for t in (a, b):
            self.release(t)
        r = self.runner()
        r.take()
        self.assertEqual(r.taken, [a])
        self.done(r, a)
        self.store.move(a, "repeat")  # asked for changes: A takes the key again before B, which never started
        self.assertIsNone(self.waits(a))
        r.take()
        self.assertEqual(r.taken, [a, a])  # the repeat goes, B still waits
        for run in r.db.open_runs():
            r.db.end_run(run["id"], "ended", 0)
        self.store.move(a, "blocked")
        r = self.runner()  # a restart: everything is read from the store
        r.take()
        self.assertEqual(r.taken, [])
        self.assertEqual(self.waits(b), f"waits for target held by #{a}")
        self.assertEqual(self.store.get(b)["exclusive"]["keys"], ["target"])
        self.store.move(a, "dropped")
        r.take()
        self.assertEqual(r.taken, [b])

    def test_a_chain_holds_from_its_first_start_until_its_root_is_done(self):
        x = self.add("X")
        y = self.add("Y", deps=[x])
        root = self.add("Root", deps=[y])
        other = self.add("Other", exclusive="deploy")
        self.assertEqual(self.store.exclusive(root, ["deploy"])["keys"], ["deploy"])
        self.assertIsNone(self.waits(other))  # the chain is not released: it holds nothing
        self.release(root)
        self.release(other)
        self.assertEqual(self.waits(other), f"waits for deploy: #{x} goes first (higher priority or lower id)")
        r = self.runner()
        r.take()
        self.assertEqual(r.taken, [x])
        self.assertEqual(self.waits(other), f"waits for deploy held by chain #{root}")
        for t in (x, y):
            self.done(r, t)
            r.take()
        self.assertEqual(r.taken, [x, y, root])  # its own tasks are inside its span
        self.assertEqual(self.waits(other), f"waits for deploy held by chain #{root}")
        self.done(r, root)
        r.take()
        self.assertEqual(r.taken[-1], other)

    def test_a_segment_holds_between_its_tasks_and_not_against_its_chain(self):
        x = self.add("X")
        y = self.add("Y", deps=[x])
        root = self.add("Root", deps=[y])
        other = self.add("Other", exclusive="schema")
        self.store.exclusive(root, ["deploy"])
        d = self.store.exclusive(x, ["schema", "deploy"], tasks=[x, y], root=root)
        self.assertEqual(d["segments"][0]["tasks"], [x, y])
        self.release(root)
        self.release(other)
        r = self.runner()
        r.take()
        self.assertEqual(sorted(r.taken), [x])  # Other comes after X (the lower id)
        self.done(r, x)
        self.assertEqual(self.waits(other), f"waits for schema held by segment #{x} #{y} of chain #{root}")
        r.take()
        self.assertEqual(r.taken, [x, y])  # the chain and its segment share deploy: nested, no conflict
        self.done(r, y)
        r.take()
        self.assertEqual(sorted(r.taken[2:]), sorted([root, other]))  # the segment is over; the chain holds deploy only
        self.assertEqual(self.store.exclusive(root, [], tasks=[x, y], remove=True)["segments"], [])

    def test_a_running_step_holds_after_its_task_is_done(self):
        a = self.add("A", exclusive="db")
        b = self.add("B", exclusive="db")
        self.release(a)
        self.release(b)
        r = self.runner()
        r.take()
        self.store.move(a, "done")  # done by its agent, its session (or finish) still runs
        r.take()
        self.assertEqual(r.taken, [a])
        self.assertEqual(self.waits(b), f"waits for db held by #{a}")
        self.done(r, a)
        r.take()
        self.assertEqual(r.taken, [a, b])

    # --- the CLI ---

    def test_the_cli_declares_shows_and_lists_keys(self):
        a = self.cli("add", "A", "--tier", "middle", "--field", "exclusive=db", "--json")
        a = json.loads(a.stdout)["id"]
        self.cli("add", "B", "--tier", "middle", "--dep", str(a))
        self.cli("add", "C", "--tier", "middle", "--field", 'exclusive=["db"]')
        refused = self.cli("field", "3", "exclusive", "two words", check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("no spaces or commas", refused.stdout + refused.stderr)
        self.cli("release", "2", "--exclusive", "deploy", "--exclusive", "db")
        self.cli("release", "3")
        self.assertIn("chain #2: db, deploy", self.cli("chain", "1", "exclusive").stdout)
        self.cli("chain", "2", "exclusive", "db", "--remove")
        self.assertEqual(json.loads(self.cli("chain", "2", "exclusive", "--json").stdout)["keys"], ["deploy"])
        self.cli("chain", "2", "exclusive", "db", "--tasks", "1", "2")
        self.cli("move", "1", "work")  # started by hand: its keys are held
        listed = self.cli("list").stdout
        self.assertIn("[waits for db held by #1]", next(x for x in listed.splitlines() if x.startswith("#3 ")))
        shown = self.cli("show", "3").stdout
        self.assertIn("exclusive: db", shown)
        self.assertIn("waits for db held by #1", shown)
        self.assertIn("db: held by #1", self.cli("exclusive").stdout)
        table = json.loads(self.cli("exclusive", "--json").stdout)
        self.assertEqual(next(k for k in table if k["key"] == "db")["waiting"], [3])
        scoped = self.cli("chain", "2", "exclusive", "x", scope=1, check=False)
        self.assertNotEqual(scoped.returncode, 0)  # a task run gives no chain keys
