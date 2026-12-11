"""Exclusion keys (docs/design/exclusion.md): the store's holders and the runner's `take()`, in process, the CLI,
and one run of the runner as a process."""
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
from tests import test_runner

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
        from tasks_lib import exclusion
        from tasks_lib.store import Store, TaskError

        class Probe(Runner):
            """Launches nothing: a launch is a run in the runner's table and the `started` event, as the runner's."""

            def launch(self, tid, message="", resume=False):
                rid = self.db.add_run(tid, backend="script", model="agent.py", cwd=str(self.root))
                self.store.mark_started(tid, rid)
                self.taken.append(tid)
                return True

            def busy_tasks(self):
                """The runner's sessions and finishes are the runs it holds open; here, the open runs of its table
                (else a done dependency whose session still runs would let its dependent go, by the random pick)."""
                return {r["task"] for r in self.db.open_runs() + self.db.finishing()}

        cls.Store, cls.Probe, cls.TaskError, cls.excl = Store, Probe, TaskError, exclusion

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

    def exclusive(self, tid) -> dict:
        """What `show` prints about the task's keys."""
        return self.store.get(tid, exclusion=True)["exclusive"]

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
        self.assertEqual(self.exclusive(b)["keys"], ["target"])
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

    def handoff(self, n):
        """N tasks in a row with key db, each also waiting for a gate (no key) kept shut: between two of them the
        next is not ready for a while, and a waiter of a higher priority never gets in."""
        gates = {i: self.add(f"Gate {i}") for i in range(1, n)}
        row = [self.add("T0", exclusive="db")]
        for i in range(1, n):
            row.append(self.add(f"T{i}", deps=[row[-1], gates[i]], exclusive="db"))
        self.release(row[-1])
        for g in gates.values():
            self.store.move(g, "blocked")  # shut: the runner does not take it
        r = self.runner()
        r.take()
        self.assertEqual(r.taken, [row[0]])
        waiter = self.add("Waiter", exclusive="db", priority=10)
        self.release(waiter)
        for i in range(1, n):
            self.done(r, row[i - 1])
            if i == n // 2:
                r = self.runner()  # a restart in the middle of the gap: the store says who holds the key
            r.take()
            self.assertNotIn(waiter, r.taken)
            self.assertEqual(self.waits(waiter), f"waits for db held by #{row[i]}")
            self.assertEqual(self.exclusive(row[i])["handed"], {"db": row[0]})
            for status in ("open", "work", "done"):  # the gate opens: the next one is ready and goes
                self.store.move(gates[i], status)
            r.take()
            self.assertEqual(r.taken[-1], row[i])
            self.assertNotIn(waiter, r.taken)
        self.done(r, row[-1])
        r.take()
        self.assertEqual(r.taken[-1], waiter)  # the last one is done: the key is free

    def test_three_tasks_in_a_row_hand_the_key_over_with_no_gap(self):
        self.handoff(3)

    def test_five_tasks_in_a_row_hand_the_key_over_with_no_gap(self):
        self.handoff(5)

    def test_two_tasks_handed_the_same_key_go_one_after_the_other(self):
        a = self.add("A", exclusive="db")
        b = self.add("B", deps=[a], exclusive="db")
        c = self.add("C", deps=[a], exclusive="db")
        self.release(b)
        self.release(c)
        r = self.runner()
        r.take()
        self.done(r, a)
        r.take()
        self.assertEqual(r.taken, [a, b])  # the lower id first
        self.assertEqual(self.waits(c), f"waits for db held by #{b}")
        self.assertEqual(self.exclusive(c), {"keys": ["db"], "holds": [], "handed": {},
                                             "waits": self.store.exclusion().waits(c)})  # it waits: it holds nothing
        self.done(r, b)
        r.take()
        self.assertEqual(r.taken, [a, b, c])

    def test_a_dropped_holder_hands_nothing_over(self):
        a = self.add("A", exclusive="db")
        b = self.add("B", deps=[a], exclusive="db")  # can never go now: what it depends on is dropped
        out = self.add("Outsider", exclusive="db")
        self.release(b)
        self.release(out)
        r = self.runner()
        r.take()
        self.assertEqual(r.taken, [a])
        self.assertEqual(self.waits(out), f"waits for db held by #{a}")
        for run in r.db.open_runs():
            r.db.end_run(run["id"], "ended", 0)
        self.store.move(a, "dropped")
        self.assertEqual(self.exclusive(b)["holds"], [])
        self.assertIsNone(self.waits(out))
        r.take()
        self.assertEqual(r.taken, [a, out])

    def test_a_task_out_of_draft_after_the_holder_was_done_takes_nothing_over(self):
        a = self.add("A", exclusive="db")
        self.release(a)
        r = self.runner()
        r.take()
        waiter = self.add("Waiter", exclusive="db", priority=10)
        self.release(waiter)
        self.done(r, a)
        late = self.add("Late", deps=[a], exclusive="db")  # made after A was done: no handoff from back then
        self.release(late)
        self.assertEqual(self.exclusive(late)["holds"], [])
        self.assertEqual(self.waits(late), f"waits for db: #{waiter} goes first (higher priority or lower id)")
        r.take()
        self.assertEqual(r.taken, [a, waiter])

    def test_a_candidate_that_cannot_go_comes_before_nobody_in_show_too(self):
        d = self.add("D")
        a = self.add("A", deps=[d], exclusive="db", priority=5)
        self.release(a)
        r = self.runner()
        r.take()
        self.assertEqual(r.taken, [d])
        self.store.move(d, "done")  # its session still runs: A cannot go yet, the runner passes it over
        b = self.add("B", exclusive="db")
        self.release(b)
        self.assertIsNone(self.waits(b))  # `show` says what the runner does: B goes
        r.take()
        self.assertEqual(r.taken, [d, b])

    def test_finished_history_is_not_read_and_get_reads_keys_only_when_asked(self):
        old = self.add("Old", exclusive="db")
        c = self.add("Chain")
        self.store.exclusive(c, ["env"])
        self.release(old)
        self.release(c)
        r = self.runner()
        r.take()
        self.done(r, old)
        self.done(r, c)
        with mock.patch.object(self.excl, "spans", wraps=self.excl.spans) as spans:
            self.assertEqual(self.store.exclusion().holders, [])  # a done task's keys, a finished chain's: nothing
            spans.assert_not_called()
            new = self.add("New", exclusive="db")
            self.release(new)
            self.store.exclusion()
            self.assertEqual(spans.call_args.args[1], [new])  # the going task only, not the history
        self.assertNotIn("exclusive", self.store.get(new))

    def test_chain_keys_go_only_to_a_task_that_heads_a_chain(self):
        x = self.add("X")
        self.add("Root", deps=[x])
        with self.assertRaisesRegex(self.TaskError, "heads no chain"):
            self.store.exclusive(x, ["db"])
        with self.assertRaisesRegex(self.TaskError, "heads no chain"):
            self.store.exclusive_root(x)  # `chain X exclusive` shows nothing under it either

    def test_a_task_s_own_key_adds_to_its_type_s_and_different_keys_run_together(self):
        (self.repo / "_echo/scripts/tasks.d/deploy.json").write_text(
            json.dumps({"exclusive": {"deploy": ["target"]}}), encoding="utf-8")
        a = self.add("A", "deploy", exclusive="db")
        b = self.add("B", exclusive="db")
        c = self.add("C", "deploy")
        d = self.add("D", exclusive="cache")
        for t in (a, b, c, d):
            self.release(t)
        self.assertEqual(self.exclusive(a)["keys"], ["db", "target"])
        r = self.runner()
        r.take()
        self.assertEqual(sorted(r.taken), sorted([a, d]))  # cache is no one else's: D runs beside A
        self.assertEqual(self.waits(b), f"waits for db held by #{a}")
        self.assertEqual(self.waits(c), f"waits for target held by #{a}")
        self.done(r, a)
        r.take()
        self.assertEqual(sorted(r.taken), sorted([a, d, b, c]))  # db and target: different keys, both go

    def test_a_task_of_a_chain_waits_while_another_chain_with_its_key_is_going(self):
        a1 = self.add("A1")
        ra = self.add("A root", deps=[a1])
        b1 = self.add("B1")
        rb = self.add("B root", deps=[b1])
        self.store.exclusive(ra, ["env"])
        self.store.exclusive(rb, ["env"])
        self.release(ra)
        self.release(rb)
        r = self.runner()
        r.take()
        self.assertEqual(r.taken, [a1])
        self.assertEqual(self.waits(b1), f"waits for env held by chain #{ra}")
        self.done(r, a1)
        r.take()
        self.assertEqual(r.taken, [a1, ra])  # between A's tasks B gets nothing
        self.done(r, ra)
        r.take()
        self.assertEqual(r.taken, [a1, ra, b1])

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
        self.cli("release", "2", "--dynamic", "--exclusive", "deploy", "--exclusive", "db")  # takes D below
        self.cli("release", "3")
        self.assertIn("chain #2: db, deploy", self.cli("chain", "1", "exclusive").stdout)
        self.cli("chain", "2", "exclusive", "db", "--remove")
        self.assertEqual(json.loads(self.cli("chain", "2", "exclusive", "--json").stdout)["keys"], ["deploy"])
        self.cli("move", "1", "work")  # started by hand: its keys are held
        listed = self.cli("list").stdout
        self.assertIn("[waits for db held by #1]", next(x for x in listed.splitlines() if x.startswith("#3 ")))
        shown = self.cli("show", "3").stdout
        self.assertIn("exclusive: db", shown)
        self.assertIn("waits for db held by #1", shown)
        self.assertIn("db: held by #1", self.cli("exclusive").stdout)
        self.cli("add", "D", "--tier", "middle", "--dep", "1", "--field", "exclusive=db")  # joins chain 2, open
        self.assertIn("db handed over from #1", self.cli("show", "4").stdout)  # A started: D holds db after it
        table = json.loads(self.cli("exclusive", "--json").stdout)
        self.assertEqual(next(k for k in table if k["key"] == "db")["waiting"], [3])
        scoped = self.cli("chain", "2", "exclusive", "x", scope=1, check=False)
        self.assertNotEqual(scoped.returncode, 0)  # a task run gives no chain keys


class RunnerProcessExclusionTests(unittest.TestCase):
    """The runner as a process, with test_runner's install, fake agent and slow type (borrowed, not inherited: its
    tests stay in test_runner)."""
    _borrowed = test_runner.RunnerTests
    setUpClass = classmethod(_borrowed.setUpClass.__func__)
    setUp, configure, env, echo, tasks, task, add, wait = (
        _borrowed.setUp, _borrowed.configure, _borrowed.env, _borrowed.echo, _borrowed.tasks, _borrowed.task,
        _borrowed.add, _borrowed.wait)
    calls, events_now, slow_type, holding, status, bg = (
        _borrowed.calls, _borrowed.events_now, _borrowed.slow_type, _borrowed.holding, _borrowed.status,
        _borrowed.bg)

    def test_a_task_waits_for_a_key_held_until_the_holder_s_finish_ends(self):
        self.slow_type()
        self.add("A", "--type", "slow", "--field", "exclusive=db")
        self.add("B", "--field", "exclusive=db")
        self.tasks("release", "1")
        self.tasks("release", "2")
        p = self.bg()
        self.wait(lambda: self.holding(), "the finish of A to start")
        t = self.task(1)  # handed in by its agent: in work until its finish passed (tasks 17)
        self.assertEqual((t["status"], bool(t["handed_in"])), ("work", True))
        self.wait(lambda: "excluded" in self.events_now(2), "B to be held back")
        self.assertIn("waits for db held by #1", self.tasks("show", "2"))
        self.assertEqual(self.status()["exclusive"][0]["waiting"], [2])
        self.assertEqual([c["task"] for c in self.calls()], [1])
        self.gate.touch()
        self.wait(lambda: self.task(2)["status"] == "done", "B to run once A's finish ended")
        self.assertEqual([c["task"] for c in self.calls()], [1, 2])
        self.echo("runner", "stop")
        p.wait(timeout=60)
