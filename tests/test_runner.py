import json
import os
import sqlite3
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from echo_lib.install import install
from tests.helpers import git

SOURCE = Path(__file__).resolve().parent.parent

# A stand-in agent (backend `script`): what it does is the task's field `mode`.
FAKE_AGENT = """import json, os, subprocess, sys, time
prompt = sys.stdin.read()
tid = os.environ["ECHO_TASK_SCOPE"]
def tasks(*a):
    return subprocess.run([sys.executable, "_echo/echo.py", "run", "tasks", *a], capture_output=True, text=True,
                          encoding="utf-8")
t = json.loads(tasks("show", tid, "--json").stdout)
mode = "fail" if __file__.endswith("fail.py") else t["fields"].get("mode", "ok")
with open(os.environ["AGENT_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"task": int(tid), "mode": mode, "session": os.environ["ECHO_AGENT_SESSION"],
                        "resume": os.environ["ECHO_AGENT_RESUME"], "prompt": prompt}) + "\\n")
if mode == "fail":
    sys.exit(3)
if mode == "limit" and not os.path.exists(os.environ["AGENT_LOG"] + ".limited"):
    open(os.environ["AGENT_LOG"] + ".limited", "w").close()
    print("Claude AI usage limit reached|" + str(int(time.time()) + 3))
    sys.exit(1)
if mode in ("net", "net-always"):
    tries = os.environ["AGENT_LOG"] + ".net"
    n = int(open(tries).read()) if os.path.exists(tries) else 0
    if mode == "net-always" or n == 0:
        open(tries, "w").write(str(n + 1))
        print("Error: read ECONNRESET")
        sys.exit(1)
if mode == "silent":
    time.sleep(600)
if mode == "lazy":
    sys.exit(0)
tasks("section", tid, "result", "done by the fake agent")
tasks("move", tid, "done")
"""

# Type `check`: after its run, the first time, asks for changes in the task it depends on.
CHECK_TYPE = """import json, subprocess, sys
step, data = sys.argv[1], json.loads(sys.stdin.read())
def tasks(*a):
    subprocess.run([sys.executable, "_echo/echo.py", "run", "tasks", *a], check=True, capture_output=True)
if step == "prepare":
    print(json.dumps({"input": "Look at task " + str(data["deps"][0]["id"]) + "."}))
elif step == "finish":
    t = data["task"]
    rounds = t["fields"].get("rounds", 0) + 1
    tasks("field", str(t["id"]), "rounds", str(rounds))
    if rounds == 1:
        work = str(t["deps"][0])
        tasks("section", work, "notes", "Rename the handler.")
        tasks("move", work, "repeat")
        tasks("move", str(t["id"]), "open")
"""

# Type `slow`: its `finish` (or, with the task's field hold=prepare, its `prepare`) logs itself and waits for the
# gate file, then marks the task.
SLOW_TYPE = """import json, os, subprocess, sys, time
step, data = sys.argv[1], json.loads(sys.stdin.read())
tid = str(data["task"]["id"])
if step == data["task"]["fields"].get("hold", "finish"):
    with open(os.environ["FINISH_LOG"], "a", encoding="utf-8") as f:
        f.write(json.dumps({"task": int(tid), "step": step, "pid": os.getpid()}) + "\\n")
    while not os.path.exists(os.environ["FINISH_GATE"]):
        time.sleep(0.1)
if step == "finish":
    subprocess.run([sys.executable, "_echo/echo.py", "run", "tasks", "field", tid, "finished",
                    str(data["task"]["fields"].get("finished", 0) + 1)], check=True, capture_output=True)
"""


class RunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):  # the install is the same for every test: made once, copied into each test's folder
        cls.template = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.template.cleanup)
        repo = Path(cls.template.name).resolve() / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        install(SOURCE, repo, ["runner"])
        cls.installed = repo

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        shutil.copytree(self.installed, self.repo)
        self.agent = self.tmp / "agent.py"
        self.agent.write_text(FAKE_AGENT, encoding="utf-8")
        (self.tmp / "fail.py").write_text(FAKE_AGENT, encoding="utf-8")
        self.agent_log = self.tmp / "agent.jsonl"
        self.configure()

    def configure(self, **cfg):
        settings = {"agent": "script", "model": str(self.agent), "poll_seconds": 0.2, "stuck_minutes": 10, **cfg}
        (self.repo / "_echo/config.json").write_text(json.dumps({"runner": settings}), encoding="utf-8")

    def env(self) -> dict:
        e = {**os.environ, "AGENT_LOG": str(self.agent_log)}
        for k in ("ECHO_ROOT", "ECHO_TASK_SCOPE"):
            e.pop(k, None)
        return e

    def echo(self, *args, check=True) -> subprocess.CompletedProcess:
        r = subprocess.run([sys.executable, "_echo/echo.py", "run", *args], cwd=self.repo, capture_output=True,
                           text=True, encoding="utf-8", env=self.env(), timeout=120)
        if check and r.returncode != 0:
            self.fail(f"{args}: {r.stdout}{r.stderr}")
        return r

    def tasks(self, *args) -> str:
        return self.echo("tasks", *args).stdout.strip()

    def task(self, tid) -> dict:
        return json.loads(self.tasks("show", str(tid), "--json"))

    def add(self, title, *args) -> str:
        return self.tasks("add", title, *args)

    def run_once(self) -> str:
        return self.echo("runner", "start", "--once").stdout

    def runner_bg(self) -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, "_echo/echo.py", "run", "runner", "start"], cwd=self.repo,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=self.env())
        self.addCleanup(lambda: p.poll() is None and p.kill())
        return p

    def wait(self, cond, what: str, seconds=60):
        end = time.time() + seconds
        while time.time() < end:
            if cond():
                return
            time.sleep(0.05)
        self.fail(f"timed out waiting for {what}")

    def calls(self) -> list[dict]:
        if not self.agent_log.exists():
            return []
        return [json.loads(x) for x in self.agent_log.read_text(encoding="utf-8").splitlines()]

    def events(self, tid) -> list[str]:
        return [e["event"] for e in json.loads(self.echo("runner", "log", "--task", str(tid), "--json").stdout)]

    def test_runs_the_graph_in_order(self):
        self.add("A")
        self.add("B", "--dep", "1")
        self.add("C")
        self.run_once()
        self.assertEqual(self.calls(), [])  # drafts are not in the pool
        self.assertIn("#1 #2", self.tasks("release", "2"))
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [1, 2])
        listed = json.loads(self.tasks("list", "--json"))  # one call for the three of them
        self.assertEqual([t["status"] for t in listed], ["done", "done", "draft"])
        self.assertIn("You work on task #1", self.calls()[0]["prompt"])
        t = listed[0]
        self.assertEqual(t["fields"]["session"], self.calls()[0]["session"])
        self.assertEqual(t["sections"][0]["text"], "done by the fake agent")
        self.assertEqual(self.events(1), ["took", "started", "ended"])
        self.assertFalse(json.loads(self.echo("runner", "status", "--json").stdout)["alive"])

    def test_the_runner_leaves_a_backlog_item_alone(self):
        self.add("Old backlog item", "--label", "backlog")
        self.add("Real")
        c = sqlite3.connect(self.repo / "_echo/tasks/tasks.db")  # made open before the backlog existed
        c.execute("UPDATE tasks SET status='open' WHERE id=1")
        c.commit()
        c.close()
        self.tasks("release", "2")
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [2])
        self.assertEqual(self.task(1)["status"], "open")

    def test_fallback_agent(self):
        self.add("A", "--field", f"model={self.tmp / 'fail.py'}", "--field", f'fallback=["script:{self.agent.as_posix()}"]')
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual([c["mode"] for c in self.calls()], ["fail", "ok"])
        self.assertEqual(self.task(1)["status"], "done")
        self.assertIn("fallback", self.events(1))

    def test_no_agent_left_blocks(self):
        self.add("A", "--field", f"model={self.tmp / 'fail.py'}")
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
        self.assertIn("limited", self.events(1))
        self.assertNotIn("blocked", self.events(1))
        first, second = self.calls()
        self.assertEqual(first["session"], second["resume"])
        self.assertIn("usage limit, which has reset now", second["prompt"])
        self.assertEqual([r[0] for r in sqlite3.connect(self.repo / "_echo/tasks/tasks.db").execute(
            "SELECT state FROM runs ORDER BY id")], ["limited", "ended"])

    def test_network_error_retries_the_same_agent(self):
        self.add("A", "--field", "mode=net", "--field", f'fallback=["script:{(self.tmp / 'fail.py').as_posix()}"]')
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.task(1)["status"], "done")
        self.assertEqual([c["mode"] for c in self.calls()], ["net", "net"])
        self.assertIn("retry", self.events(1))
        self.assertNotIn("fallback", self.events(1))

    def test_network_error_retries_then_falls_back(self):
        self.add("A", "--field", "mode=net-always", "--field", f"fallback=[\"script:{self.agent.as_posix()}\"]")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(len(self.calls()), 5)  # the first run, 3 retries, then the fallback (also net-always)
        self.assertEqual(self.task(1)["status"], "blocked")
        self.assertIn("fallback", self.events(1))

    def test_usage_limit_shows_in_status(self):
        self.configure(limit_minutes=1)
        self.add("A", "--field", f"model={self.tmp / 'limit.py'}")
        (self.tmp / "limit.py").write_text("print(\"You've hit your session limit\")\nraise SystemExit(1)\n",
                                           encoding="utf-8")
        self.tasks("release", "1")
        self.runner_bg()
        self.wait(lambda: "limited" in self.events(1), "the limit")
        st = json.loads(self.echo("runner", "status", "--json").stdout)
        self.assertEqual(list(st["limits"]), ["script"])
        self.assertIn("script: usage limit until", self.echo("runner", "status").stdout)
        self.assertEqual(self.task(1)["status"], "work")
        self.echo("runner", "stop")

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
        self.assertIn("Nothing happened in your session", calls[1]["prompt"])
        self.assertEqual(self.task(1)["status"], "blocked")
        self.assertEqual(self.events(1).count("stuck"), 2)

    def test_cancel_stops_the_agent(self):
        self.add("A", "--field", "mode=silent")
        self.tasks("release", "1")
        p = self.runner_bg()
        self.wait(lambda: self.calls(), "the agent to start")
        st = json.loads(self.echo("runner", "status", "--json").stdout)
        self.assertTrue(st["alive"])
        self.assertEqual([(r["task"], r["backend"]) for r in st["runs"]], [(1, "script")])
        self.assertIn("already running", self.echo("runner", "start", check=False).stderr)
        self.tasks("move", "1", "dropped")
        self.wait(lambda: "cancelled" in self.events(1), "the cancel")
        self.echo("runner", "stop")
        p.wait(timeout=60)
        self.assertEqual(self.task(1)["status"], "dropped")

    def test_restart_continues_the_session(self):
        self.add("A", "--field", "mode=silent")
        self.tasks("release", "1")
        p = self.runner_bg()
        self.wait(lambda: self.calls(), "the agent to start")
        self.echo("runner", "stop")
        p.wait(timeout=60)
        self.tasks("field", "1", "mode", "ok")
        self.run_once()
        calls = self.calls()
        self.assertEqual(calls[1]["resume"], calls[0]["session"])
        self.assertIn("previous run stopped unfinished", calls[1]["prompt"])
        self.assertEqual(self.task(1)["status"], "done")

    def test_a_queued_session_gets_the_notes_set_after_its_run(self):
        self.add("A", "--field", "mode=silent")
        self.tasks("release", "1")
        p = self.runner_bg()
        self.wait(lambda: self.calls(), "the agent to start")
        self.echo("runner", "stop")
        p.wait(timeout=60)
        self.tasks("field", "1", "mode", "ok")
        self.tasks("section", "1", "dev merged", "Sync #9 merged dev into your branch.")  # its message predates it
        self.run_once()
        prompt = self.calls()[1]["prompt"]
        self.assertIn("previous run stopped unfinished", prompt)
        self.assertIn("## dev merged\nSync #9 merged dev into your branch.", prompt)

    def test_type_script_repeats_the_task_it_checks(self):
        (self.repo / "_echo/scripts/check_type.py").write_text(CHECK_TYPE, encoding="utf-8")
        (self.repo / "_echo/scripts/tasks.d/check.json").write_text(
            json.dumps({"types": {"check": "scripts/check_type.py"}}), encoding="utf-8")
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

    def slow_type(self) -> None:
        (self.repo / "_echo/scripts/slow_type.py").write_text(SLOW_TYPE, encoding="utf-8")
        (self.repo / "_echo/scripts/tasks.d/slow.json").write_text(
            json.dumps({"types": {"slow": "scripts/slow_type.py"}}), encoding="utf-8")
        self.finish_log, self.gate = self.tmp / "finish.jsonl", self.tmp / "gate"

    def holding(self) -> list[dict]:
        if not self.finish_log.exists():
            return []
        return [json.loads(x) for x in self.finish_log.read_text(encoding="utf-8").splitlines()]

    def status(self) -> dict:
        return json.loads(self.echo("runner", "status", "--json").stdout)

    def bg(self, *args) -> subprocess.Popen:
        e = {**self.env(), "FINISH_LOG": str(self.finish_log), "FINISH_GATE": str(self.gate)}
        p = subprocess.Popen([sys.executable, "_echo/echo.py", "run", "runner", "start", *args], cwd=self.repo,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=e)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        return p

    def assert_beats(self) -> None:
        first = self.status()["heartbeat"]
        self.wait(lambda: self.status()["heartbeat"] != first, "a fresh heartbeat")
        self.assertTrue(self.status()["alive"])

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
        st = self.status()
        self.assertEqual(sorted(f["task"] for f in st["finishing"]), [1, 2])
        self.add("Meanwhile")
        self.tasks("release", "4")
        self.wait(lambda: self.task(4)["status"] == "done", "a task to run while the finishes wait")
        self.assertNotIn(3, [c["task"] for c in self.calls()])  # its dependency's finish still runs
        self.assertIsNone(p.poll())  # --once waits for the finishes
        self.gate.touch()
        p.wait(timeout=60)
        self.assertEqual([self.task(t)["status"] for t in (1, 2, 3, 4)], ["done"] * 4)
        self.assertEqual([self.task(t)["fields"]["finished"] for t in (1, 2)], [1, 1])
        self.assertEqual(self.status()["finishing"], [])
        calls = [c["task"] for c in self.calls()]
        self.assertGreater(calls.index(3), calls.index(4))

    def test_the_runner_asks_for_a_tasks_bundle_that_knows_suspended_chains(self):
        store = self.repo / "_echo/scripts/tasks_lib/store.py"
        store.write_text(store.read_text(encoding="utf-8").replace("def suspended_tasks", "def old_suspended_tasks"),
                         encoding="utf-8")
        r = self.echo("runner", "status", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("needs a newer tasks bundle", r.stderr)

    def pick_counts(self, setup: str, draws: int) -> dict:
        """`pick_ready` called `draws` times on the ready tasks that `setup` (Python, makes `ready`) builds, with a
        seeded generator (the same counts every run); {id: how often it was picked}."""
        code = "\n".join([
            "import json, random, sys",
            "sys.path.insert(0, '_echo/scripts')",
            "from runner_lib.loop import pick_ready",
            setup,
            "rng, count = random.Random(7), {}",
            f"for _ in range({draws}):",
            "    t = pick_ready(ready, rng)['id']",
            "    count[t] = count.get(t, 0) + 1",
            "print(json.dumps(count))"])
        r = subprocess.run([sys.executable, "-c", code], cwd=self.repo, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return {int(k): v for k, v in json.loads(r.stdout).items()}

    def test_a_higher_priority_is_picked_more_often_and_none_is_left_out(self):
        count = self.pick_counts("ready = [{'id': i, 'fields': {'priority': p}} for i, p in enumerate((0, 4, -4, 10))]",
                                 20000)
        self.assertTrue(all(count.get(i, 0) > 0 for i in range(4)), count)  # nothing starves, -4 included
        self.assertGreater(count[1], 3 * count[0])  # 1.5 ** 4 = 5 times the default's weight
        self.assertGreater(count[0], 3 * count[2])  # and the default 5 times a -4
        self.assertAlmostEqual(count[3] / count[1], 1.5 ** 6, delta=1.5 ** 6 / 4)
        self.assertGreater(count[3], count[0] + count[1] + count[2])  # the highest is taken first in most picks

    def test_a_priority_does_not_fade_in_a_long_queue(self):
        # one p3 task among 30 p0 tasks: the level weighs 1.5 ** 3 against 1, whatever the number of tasks in it
        count = self.pick_counts("ready = [{'id': i, 'fields': {'priority': 3 if i == 0 else 0}} for i in range(31)]",
                                 4000)
        self.assertAlmostEqual(count[0] / 4000, 3.375 / 4.375, delta=0.04)  # 77%, not 3.375 / 33.375 = 10%
        self.assertEqual(max(i for i in count), 1)  # of the p0 level the lowest id goes: 1; no other

    def test_equal_priorities_go_lowest_id_first(self):
        for fields in ("{}", "{'priority': 3}", "{'priority': 'high'}", "{'priority': 11}"):  # all equal to each other
            count = self.pick_counts(f"ready = [{{'id': i, 'fields': {fields}}} for i in (4, 7, 9)]", 200)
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
        code = "\n".join([
            "import json, os, random, sys",
            "sys.path.insert(0, '_echo/scripts')",
            "from pathlib import Path",
            "from runner_lib.loop import Runner",
            "from tasks_lib.store import Store, main_checkout",
            "class Probe(Runner):",
            "    taken = []",
            "    def launch(self, tid, message='', resume=False):",
            "        self.taken.append(tid)",
            "        return True",
            "root = Path('.').resolve()",
            "store = Store(main_checkout(root))",
            "store.claim = lambda tid: True  # nothing changes: the same tasks are ready at every call",
            "r = Probe(root, store, {'threads': 1}, out=open(os.devnull, 'w'), rng=random.Random(11))",
            "for _ in range(600):",
            "    r.take()",
            "print(json.dumps(r.taken))"])
        r = subprocess.run([sys.executable, "-c", code], cwd=self.repo, capture_output=True, text=True, timeout=120,
                           env=self.env())
        self.assertEqual(r.returncode, 0, r.stderr)
        taken = json.loads(r.stdout)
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
        st = self.status()
        self.assertEqual(st["suspended"], {"2": [1, 2]})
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
        time.sleep(2)  # B would be taken within a poll or two
        self.assertEqual([c["task"] for c in self.calls()], [1])
        self.assertEqual(self.task(2)["status"], "open")
        self.tasks("chain", "2", "resume")
        self.wait(lambda: self.task(2)["status"] == "done", "B to run after the resume")
        self.echo("runner", "stop")
        p.wait(timeout=60)

    def test_reminder_of_a_suspended_chain_waits_for_the_resume_even_after_a_restart(self):
        self.slow_type()
        self.add("A", "--type", "slow", "--field", "mode=lazy")  # its agent ends without moving the task
        self.tasks("release", "1")
        p = self.bg("--once")
        self.wait(lambda: self.holding(), "the finish to start")
        self.tasks("chain", "1", "suspend")
        self.gate.touch()
        p.wait(timeout=60)  # --once does not wait for a session that waits for the resume
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.task(1)["status"], "work")
        self.bg("--once").wait(timeout=60)  # a new runner: still suspended, nothing starts
        self.assertEqual(len(self.calls()), 1)
        self.tasks("chain", "1", "resume")
        self.bg("--once").wait(timeout=60)
        self.assertEqual(len(self.calls()), 3)  # reminded twice more, then three in a row
        self.assertEqual(self.task(1)["status"], "blocked")

    def test_restart_reminds_a_task_whose_session_ended_unfinished(self):
        self.slow_type()
        self.add("A", "--type", "slow", "--field", "mode=lazy")  # its agent ends without moving the task
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.holding(), "the finish to start")
        self.echo("runner", "stop")  # the reminder would be made after the loop ended: it is lost with the runner
        self.gate.touch()
        p.wait(timeout=60)
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.task(1)["status"], "work")
        self.bg("--once").wait(timeout=60)  # the new runner reminds it, as it would without the restart
        self.assertEqual(len(self.calls()), 3)  # the three unfinished sessions in a row are counted across it
        self.assertEqual(self.task(1)["status"], "blocked")

    def test_long_prepare_keeps_the_heartbeat(self):
        self.slow_type()
        self.add("A", "--type", "slow", "--field", "hold=prepare")
        self.tasks("release", "1")
        p = self.bg("--once")
        self.wait(lambda: self.holding(), "the prepare to hold")
        self.assert_beats()
        self.assertIn("already running", self.echo("runner", "start", check=False).stderr)
        self.gate.touch()
        p.wait(timeout=60)
        self.assertEqual(self.task(1)["status"], "done")

    def test_stop_waits_for_the_finish(self):
        self.slow_type()
        self.add("A", "--type", "slow")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.holding(), "the finish to start")
        self.echo("runner", "stop")
        self.gate.touch()
        p.wait(timeout=60)
        self.assertEqual(self.task(1)["fields"]["finished"], 1)
        self.assertEqual(self.status()["finishing"], [])
        self.assertIn("ended", self.events(1))

    def test_finish_cut_by_a_dead_runner_runs_again(self):
        self.slow_type()
        self.add("A", "--type", "slow")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.holding(), "the finish to start")
        orphan = self.holding()[0]["pid"]
        for pid in (self.status()["pid"], orphan):  # the runner (echo.py runs it as a child) and its finish
            subprocess.run(["taskkill", "/F", "/PID", str(pid)] if os.name == "nt" else ["kill", "-9", str(pid)],
                           capture_output=True)
        p.wait()
        db = sqlite3.connect(self.repo / "_echo/tasks/tasks.db")
        with db:  # a minute has passed: the dead runner's place is free
            db.execute("UPDATE runner SET heartbeat='2000-01-01T00:00:00+00:00'")
        db.close()
        self.gate.touch()
        e = {**self.env(), "FINISH_LOG": str(self.finish_log), "FINISH_GATE": str(self.gate)}
        r = subprocess.run([sys.executable, "_echo/echo.py", "run", "runner", "start", "--once"], cwd=self.repo,
                           capture_output=True, text=True, encoding="utf-8", env=e, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("recover-finish", self.events(1))
        self.assertEqual(self.task(1)["fields"]["finished"], 1)
        self.assertEqual(len(self.calls()), 1)  # the session is not run again
        self.assertEqual(self.status()["finishing"], [])

    def test_prepare_failure_blocks(self):
        (self.repo / "_echo/scripts/bad_type.py").write_text("import sys\nprint('no input')\nsys.exit(1)\n",
                                                             encoding="utf-8")
        (self.repo / "_echo/scripts/tasks.d/bad.json").write_text(json.dumps({"types": {"bad": "scripts/bad_type.py"}}),
                                                                  encoding="utf-8")
        self.add("A", "--type", "bad")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.calls(), [])
        t = self.task(1)
        self.assertEqual(t["status"], "blocked")

    def test_resume_past_the_cache_ttl_is_a_problem(self):
        self.add("A", "--field", "ttl=1m")
        chat = self.tmp / "chat.jsonl"
        chat.write_text("{}\n", encoding="utf-8")
        os.utime(chat, (time.time() - 120, time.time() - 120))
        scripts = self.repo / "_echo/scripts"
        code = f"""import sys
sys.path[:0] = [{str(scripts)!r}, {str(scripts.parent)!r}]
from pathlib import Path
from tasks_lib.store import Store
from runner_lib.loop import Runner, ttl_of, seconds
root = Path({str(self.repo)!r})
r = Runner(root, Store(root), {{}})
t = r.store.get(1)
assert (ttl_of(t, {{}}, r.cfg), ttl_of(t, {{"ttl": "5m"}}, r.cfg), seconds("1h"), seconds("90s")) == ("1m", "5m", 3600, 90)
last = {{"backend": "claude", "chat": {str(chat)!r}, "log": None}}
r.check_ttl(t, {{"ttl": "1h"}}, last)  # within its TTL
r.check_ttl(t, {{}}, last)  # 2 min after, TTL 1 min
r.check_ttl(t, {{}}, {{**last, "backend": "script"}})  # no cache: no problem
"""
        p = subprocess.run([sys.executable, "-c", code], cwd=self.repo, capture_output=True, text=True, env=self.env())
        self.assertEqual(p.returncode, 0, p.stderr)
        got = json.loads(self.echo("problems", "list", "--json").stdout)
        self.assertEqual([(x["source"], x["task"]) for x in got], [("runner", 1)])
        self.assertIn("past its cache TTL 1m", got[0]["text"])
        self.assertIn("ttl-missed", self.events(1))

    def test_problems_add_list_close(self):
        self.echo("problems", "add", "first", "--source", "me")
        self.echo("problems", "add", "second", "--task", "3")
        got = json.loads(self.echo("problems", "list", "--json").stdout)
        self.assertEqual([(x["text"], x["source"], x["task"]) for x in got], [("second", "cli", 3), ("first", "me", None)])
        self.echo("problems", "close", str(got[1]["id"]))
        self.assertEqual([x["text"] for x in json.loads(self.echo("problems", "list", "--json").stdout)], ["second"])
        self.assertEqual(len(json.loads(self.echo("problems", "list", "--all", "--json").stdout)), 2)
        self.echo("problems", "close", "--all")
        self.assertEqual(json.loads(self.echo("problems", "list", "--json").stdout), [])
        self.assertEqual((self.repo / "_echo/problems/.gitignore").read_text(encoding="utf-8"), "*\n")


if __name__ == "__main__":
    unittest.main()
