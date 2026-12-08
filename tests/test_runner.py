import json
import os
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


class RunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        install(SOURCE, self.repo, ["runner"])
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
            time.sleep(0.2)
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
        self.assertEqual([self.task(t)["status"] for t in (1, 2, 3)], ["done", "done", "draft"])
        self.assertIn("You work on task #1", self.calls()[0]["prompt"])
        t = self.task(1)
        self.assertEqual(t["fields"]["session"], self.calls()[0]["session"])
        self.assertEqual(t["sections"][0]["text"], "done by the fake agent")
        self.assertEqual(self.events(1), ["took", "started", "ended"])
        self.assertFalse(json.loads(self.echo("runner", "status", "--json").stdout)["alive"])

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


if __name__ == "__main__":
    unittest.main()
