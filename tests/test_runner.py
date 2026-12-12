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
from unittest import mock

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
                        "resume": os.environ["ECHO_AGENT_RESUME"], "job": os.environ["ECHO_AGENT_JOB"],
                        "prompt": prompt}) + "\\n")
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
if mode in ("orphan", "resumed"):  # a process of its session that left its tree (opencode's launcher on Windows)
    spawn = ("import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)', "
             "'--session', sys.argv[1]], creationflags=0x208 if sys.platform == 'win32' else 0, "
             "start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
             "print(p.pid)")
    session = os.environ["ECHO_AGENT_SESSION"] or os.environ["ECHO_AGENT_RESUME"]
    pid = subprocess.run([sys.executable, "-c", spawn, session], capture_output=True,
                         text=True).stdout.strip()  # its parent is gone when this returns
    with open(os.environ["AGENT_LOG"] + ".orphan.tmp", "w") as f:
        f.write(pid)
    os.replace(os.environ["AGENT_LOG"] + ".orphan.tmp", os.environ["AGENT_LOG"] + ".orphan")
if mode in ("silent", "orphan"):  # hangs; "resumed" goes on to hand its task in
    time.sleep(600)
if mode == "lazy":
    sys.exit(0)
tasks("section", tid, "result", "done by the fake agent")
tasks("move", tid, "done")
if mode == "linger":  # handed in, its process goes on
    time.sleep(600)
"""

# Type `wishes`: its first `finish` sends the task back to its session.
WISHES_TYPE = """import json, subprocess, sys
step, data = sys.argv[1], json.loads(sys.stdin.read())
tid = str(data["task"]["id"])
if step == "finish" and data["task"]["handed_in"] and not data["task"]["fields"].get("sent"):
    for a in (("field", tid, "sent", "true"), ("move", tid, "repeat")):
        subprocess.run([sys.executable, "_echo/echo.py", "run", "tasks", *a], check=True, capture_output=True)
"""

# Type `full`: its prepare gives the whole input to a fresh session, nothing to a resumed one.
FULL_TYPE = """import json, sys
step, data = sys.argv[1], json.loads(sys.stdin.read())
if step == "prepare":
    print(json.dumps({} if data["resume"] else {"input": "THE WHOLE INPUT"}))
"""

# Type `gated`, no hand-in type: its `finish` does its work only on a task at done, as a type script from before the
# hand-in did.
GATED_TYPE = """import json, subprocess, sys
step, data = sys.argv[1], json.loads(sys.stdin.read())
if step == "finish" and data["task"]["status"] == "done":
    subprocess.run([sys.executable, "_echo/echo.py", "run", "tasks", "field", str(data["task"]["id"]), "finished", "1"],
                   check=True, capture_output=True)
"""

# Type `failing`: its `finish` fails.
FAILING_TYPE = """import sys
sys.stdin.read()
if sys.argv[1] == "finish":
    print("the finish broke")
    sys.exit(1)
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


class RunnerRepo:
    """A repo with the runner installed, its stand-in agent and helpers; each class installs once."""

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

    def configure(self, tiers=None, **cfg):
        settings = {"poll_seconds": 0.2, "stuck_minutes": 10, **cfg}
        tiers = tiers or {t: {"agent": "script", "model": str(self.agent)} for t in ("junior", "middle", "senior")}
        (self.repo / "_echo/config.json").write_text(json.dumps({"tiers": tiers, "runner": settings}), encoding="utf-8")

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
        """A task has a model; most tests here are not about which. A lone `model=` is the script agent's model."""
        fields = [a for a in args if a.startswith(("agent=", "model="))]
        if any(f.startswith("model=") for f in fields) and not any(f.startswith("agent=") for f in fields):
            args = (*args, "--field", "agent=script")
        elif not fields and not {"backlog", "--backlog", "--tier"} & set(args):
            args = (*args, "--tier", "middle")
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

    def events_now(self, tid) -> list[str]:  # the same events, read from the database: a poll costs no process start
        c = sqlite3.connect(self.repo / "_echo/tasks/tasks.db")
        try:
            return [r[0] for r in c.execute("SELECT event FROM runner_events WHERE task=? ORDER BY id", (tid,))]
        except sqlite3.OperationalError:  # the runner has not made its tables yet
            return []
        finally:
            c.close()

    def type_script(self, name: str, code: str, hand_in: bool) -> None:
        """Task type `name` run by `code`; with `hand_in`, a hand-in type (done only after its finish)."""
        (self.repo / f"_echo/scripts/{name}_type.py").write_text(code, encoding="utf-8")
        d = {"types": {name: f"scripts/{name}_type.py"}, **({"hand_in": [name]} if hand_in else {})}
        (self.repo / f"_echo/scripts/tasks.d/{name}.json").write_text(json.dumps(d), encoding="utf-8")

    def slow_type(self, hand_in: bool = False) -> None:
        self.type_script("slow", SLOW_TYPE, hand_in)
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


class RunnerTests(RunnerRepo, unittest.TestCase):
    def test_spend_per_run_round_task_model_and_chain(self):
        self.add("A")
        self.add("B", "--dep", "1")
        self.add("C")
        self.tasks("release", "2")
        self.tasks("release", "3")
        self.run_once()
        self.assertIn("no spend recorded", self.echo("runner", "spend").stdout)  # the script backend tells none
        c = sqlite3.connect(self.repo / "_echo/tasks/tasks.db")
        spent = lambda n, cost=None: json.dumps({"input": n, "output": 1, "reasoning": 0, "cache_read": 2,
                                                 "cache_write": 0, "messages": 1, "cost": cost})
        with c:
            c.execute("UPDATE runs SET backend='claude', model='opus', spend=? WHERE task=1", (spent(10),))
            c.execute("UPDATE runs SET backend='opencode', model='flash', spend=? WHERE task=2", (spent(5, 0.5),))
            c.execute("UPDATE runs SET spend=? WHERE task=3", (json.dumps({"error": "boom"}),))
            c.execute("INSERT INTO runs (task, backend, model, started, state, spend) VALUES (1, 'claude', 'opus', "
                      "'2026-12-11T09:00:00+00:00', 'ended', ?)", (spent(20),))
        c.close()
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
        self.assertEqual(self.calls()[0]["job"], "task")  # the agent's hooks give a task session echo's index
        t = listed[0]
        self.assertEqual(t["fields"]["session"], self.calls()[0]["session"])
        self.assertEqual(t["sections"][0]["text"], "done by the fake agent")
        self.assertEqual(self.events(1), ["took", "started", "ended"])
        self.assertFalse(json.loads(self.echo("runner", "status", "--json").stdout)["alive"])

    def test_a_tier_gives_the_agent_and_model(self):
        tiers = {"junior": {"agent": "script", "model": str(self.agent)},
                 "middle": {"agent": "script", "model": str(self.tmp / "fail.py")},
                 "senior": {"agent": "script", "model": str(self.agent)}}
        self.configure(tiers=tiers)
        self.add("Easy", "--tier", "junior")
        self.add("Medium", "--tier", "middle", "--field", f'fallback=["script:{self.agent.as_posix()}"]')
        self.tasks("release", "2")
        self.tasks("release", "1")
        log = self.run_once()
        self.assertEqual({c["task"]: c["mode"] for c in self.calls()}, {1: "ok", 2: "ok"})  # 2 failed, then fell back
        self.assertIn("fail.py", log.split("#2", 1)[1])  # the middle tier's model started task 2
        self.assertEqual([self.task(t)["status"] for t in (1, 2)], ["done", "done"])

    def test_a_task_s_own_pair_is_used_not_the_tier(self):
        self.configure(tiers={t: {"agent": "script", "model": str(self.tmp / "fail.py")}
                              for t in ("junior", "middle", "senior")})
        self.add("A", "--field", "agent=script", "--field", f"model={self.agent}")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual([c["mode"] for c in self.calls()], ["ok"])

    def test_a_type_s_agent_beats_the_tier_and_a_tier_gives_its_effort(self):
        self.configure(tiers={t: {"agent": "script", "model": str(self.agent)} | ({"effort": "low"} if t == "middle" else {})
                              for t in ("junior", "middle", "senior")})
        cfg = json.loads((self.repo / "_echo/config.json").read_text(encoding="utf-8"))
        cfg["type_agents"] = {"owner-check": {"agent": "codex", "model": "gpt-6.2-astra", "effort": "medium"},
                              "tests": "senior"}
        (self.repo / "_echo/config.json").write_text(json.dumps(cfg), encoding="utf-8")
        scripts = str(self.repo / "_echo/scripts")
        sys.path.insert(0, scripts)
        self.addCleanup(sys.path.remove, scripts)
        ours = lambda: [m for m in sys.modules if m.split(".")[0] in ("runner_lib", "tasks_lib", "agents", "problems",
                                                                        "studio_lib")]
        saved = {m: sys.modules.pop(m) for m in ours()}
        self.addCleanup(lambda: [sys.modules.pop(m) for m in ours()] and None or sys.modules.update(saved))
        from runner_lib.loop import agent_chain
        from tasks_lib.store import TaskError
        chain = lambda ttype, chosen=None, **f: agent_chain({"id": 1, "type": ttype, "fields": f}, chosen or {},
                                                            self.repo)[0]
        astra = {"backend": "codex", "model": "gpt-6.2-astra", "effort": "medium"}
        self.assertEqual(chain("owner-check", tier="middle"), astra)  # the type's agent, over the task's tier
        self.assertEqual(chain("owner-check", tier="middle", effort="high")["effort"], "high")  # the task's effort first
        self.assertEqual(chain("tests", tier="junior"), {"backend": "script", "model": str(self.agent), "effort": None})
        self.assertEqual(chain("work", tier="middle")["effort"], "low")  # the tier's effort
        self.assertEqual(chain("owner-check", agent="claude", model="opus")["backend"], "claude")  # the task's own pair
        self.assertEqual(chain("owner-check", {"agent": "script", "model": "m"})["model"], "m")  # prepare's
        self.assertEqual(chain("owner-check"), astra)  # no tier needed: the type gives the agent
        cfg["type_agents"] = {"owner-check": "chief"}
        (self.repo / "_echo/config.json").write_text(json.dumps(cfg), encoding="utf-8")
        with self.assertRaisesRegex(TaskError, "'owner-check' names neither a tier"):
            chain("owner-check", tier="middle")

    def test_no_tiers_no_runner_and_the_tasks_stay_open(self):
        self.add("A")
        self.tasks("release", "1")
        (self.repo / "_echo/config.json").write_text(
            json.dumps({"runner": {"agent": "claude", "model": "opus", "poll_seconds": 0.2}}), encoding="utf-8")
        r = self.echo("runner", "start", "--once", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("defines no model tiers", r.stderr)
        self.assertIn('"model": "opus"', r.stderr)  # the block to add, built from the old runner settings
        self.assertEqual((self.calls(), self.task(1)["status"]), ([], "open"))

    def test_a_tier_missing_from_the_config_names_it(self):
        self.configure(tiers={"junior": {"agent": "script", "model": str(self.agent)}})
        r = self.echo("runner", "start", "--once", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("'middle'", r.stderr)

    def test_a_task_without_a_model_waits_open_with_a_problem_until_it_has_one(self):
        self.add("A")
        self.tasks("release", "1")
        self.tasks("field", "1", "tier", "--remove")  # the tier taken away after the release
        log = self.run_once()
        self.assertEqual((self.calls(), self.task(1)["status"]), ([], "open"))  # waiting, not blocked
        self.assertIn("waiting #1", log)
        texts = [x["text"] for x in json.loads(self.echo("problems", "list", "--json").stdout)]
        self.assertEqual(len(texts), 1)
        self.assertIn("task #1: it has no tier and no agent and model", texts[0])
        self.run_once()  # a restart: the same problem is not added again
        self.assertEqual(len(json.loads(self.echo("problems", "list", "--json").stdout)), 1)
        self.tasks("field", "1", "tier", "junior")
        self.run_once()
        self.assertEqual((len(self.calls()), self.task(1)["status"]), (1, "done"))
        self.assertEqual(json.loads(self.echo("problems", "list", "--json").stdout), [])  # closed with the fix

    def test_an_agent_alone_is_no_model(self):
        self.add("A")
        self.tasks("release", "1")
        self.tasks("field", "1", "tier", "--remove")
        self.tasks("field", "1", "agent", "script")
        self.run_once()
        self.assertEqual((self.calls(), self.task(1)["status"]), ([], "open"))
        texts = [x["text"] for x in json.loads(self.echo("problems", "list", "--json").stdout)]
        self.assertIn("names only an agent", texts[0])

    def test_a_tier_that_stops_resolving_waits_too(self):
        self.add("A")
        self.tasks("release", "1")
        self.configure(tiers={"junior": {"agent": "script", "model": str(self.agent)},
                              "middle": {"agent": "script", "model": str(self.agent)}, "senior": {}})
        r = self.echo("runner", "start", "--once", check=False)  # the config lost the senior tier: no start
        self.assertEqual((r.returncode, self.task(1)["status"]), (1, "open"))
        self.configure()  # fixed: the same task runs, nobody had to move it back
        self.run_once()
        self.assertEqual(self.task(1)["status"], "done")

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
        self.wait(lambda: "limited" in self.events_now(1), "the limit")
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
        self.assertEqual(json.loads(self.echo("problems", "list", "--json").stdout), [])  # the project's own type

    def test_a_failed_step_of_a_bundles_task_type_is_echos_problem(self):
        (self.repo / "_echo/scripts/bad_type.py").write_text("import sys\nprint('boom')\nsys.exit(1)\n", encoding="utf-8")
        (self.repo / "_echo/scripts/tasks.d/bad.json").write_text(json.dumps({"types": {"bad": "scripts/bad_type.py"}}),
                                                                  encoding="utf-8")
        marks = self.repo / "_echo/bundles.json"  # the script is now one a bundle delivers
        data = json.loads(marks.read_text(encoding="utf-8-sig"))
        data["fake"] = {"version": "1", "items": {"file:scripts/bad_type.py": "h"}}
        marks.write_text(json.dumps(data), encoding="utf-8")
        self.add("A", "--type", "bad")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.task(1)["status"], "blocked")
        got = json.loads(self.echo("problems", "list", "--echo", "--json").stdout)
        self.assertEqual([(x["source"], x["task"]) for x in got], [("runner", 1)])
        self.assertIn("prepare step scripts/bad_type.py failed (boom): boom", got[0]["text"])  # the first line shows
        self.assertEqual(got[0]["kind"], "step-failed:prepare:scripts/bad_type.py")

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
        self.assertEqual([(x["source"], x["task"], x["echo"], x["kind"]) for x in got],
                         [("runner", 1, 1, "ttl-missed")])  # echo's own, and named: one report title for all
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

    def test_echo_problems_are_marked_and_sent_only_on_the_owners_word(self):
        self.echo("problems", "add", "ours", "--source", "me")
        self.echo("problems", "add", "runner lost a task", "--source", "runner", "--echo")
        got = json.loads(self.echo("problems", "list", "--echo", "--json").stdout)
        self.assertEqual([(x["text"], x["echo"], x["sent"]) for x in got], [("runner lost a task", 1, None)])
        self.assertEqual([x["echo"] for x in json.loads(self.echo("problems", "list", "--json").stdout)], [1, 0])
        self.assertIn(" echo ", self.echo("problems", "list", "--echo").stdout)
        shown = self.echo("problems", "send").stdout  # no --yes: only shows, gh is not run
        self.assertIn("runner lost a task", shown)
        self.assertNotIn("ours", shown)
        self.assertIn("Nothing sent", shown)
        self.assertIsNone(json.loads(self.echo("problems", "list", "--echo", "--json").stdout)[0]["sent"])

    def _problems_module(self):
        sys.path.insert(0, str(self.repo / "_echo/scripts"))
        self.addCleanup(sys.path.remove, str(self.repo / "_echo/scripts"))
        sys.modules.pop("problems", None)
        self.addCleanup(sys.modules.pop, "problems", None)
        import problems
        return problems

    def _fake_gh(self, problems, issues=(), no_label=False, outcome=None, on_list=None):
        """Only `gh` is faked (the db is found with a real git call). issues: titles of open issues in the
        repository (an issue created later joins them); no_label: it has no such label; outcome: a result for every
        call, or an exception to raise; on_list: called when gh is asked for the open issues."""
        real, calls, titles = subprocess.run, [], list(issues)

        def done(out="", code=0, err=""):
            return subprocess.CompletedProcess([], code, stdout=out, stderr=err)

        def run(cmd, *a, **k):
            if cmd[0] != "gh":
                return real(cmd, *a, **k)
            calls.append(cmd)
            if isinstance(outcome, Exception):
                raise outcome
            if outcome is not None:
                return outcome
            if cmd[1:3] == ["issue", "list"]:
                if on_list:
                    on_list()
                return done(json.dumps([{"title": t, "url": f"https://github.com/o/echo/issues/{i + 50}"}
                                        for i, t in enumerate(titles)]))
            if cmd[1:3] == ["issue", "create"]:
                if no_label and "--label" in cmd:
                    return done(code=1, err="could not add label: 'from-consumer' not found")
                titles.append(cmd[cmd.index("--title") + 1])
                return done(f"https://github.com/o/echo/issues/{len(calls)}")
            return done()
        self.enterContext(mock.patch.object(problems.subprocess, "run", side_effect=run))
        return calls

    def test_send_preview_calls_nothing_and_names_the_ids_to_send(self):
        problems = self._problems_module()
        problems.add("not ours", source="x", root=self.repo)
        a = problems.add("step failed", source="matt-flow", root=self.repo, echo=True)
        b = problems.add("skill skipped", source="skill", root=self.repo, echo=True)
        calls = self._fake_gh(problems)
        n, text = problems.send("o/echo", root=self.repo)
        self.assertEqual((n, calls), (0, []))
        self.assertIn("step failed", text)
        self.assertIn("skill skipped", text)
        self.assertNotIn("not ours", text)
        self.assertIn(f"send --yes {a},{b}", text)
        self.assertEqual(problems.send(yes=[], root=self.repo)[0], -1)  # a bare --yes names nothing
        self.assertEqual(calls, [])
        bare = self.echo("problems", "send", "--yes", check=False)  # the CLI wants the ids too
        self.assertNotEqual(bare.returncode, 0)
        self.assertEqual(len(problems.unsent(self.repo)), 2)

    def test_send_opens_one_report_per_problem_and_never_sends_one_twice(self):
        problems = self._problems_module()
        (self.repo / "_echo/VERSION").write_text("9.8.7", encoding="utf-8")
        problems.add("not ours", source="x", root=self.repo)
        a = problems.add("step failed", source="matt-flow", task=42, root=self.repo, echo=True)
        b = problems.add("skill skipped", source="skill", root=self.repo, echo=True)
        calls = self._fake_gh(problems)
        n, text = problems.send("o/echo", yes=[a, b], root=self.repo)
        self.assertEqual(n, 2)
        creates = [c for c in calls if c[1:3] == ["issue", "create"]]
        self.assertEqual([c[3:5] for c in creates], [["--repo", "o/echo"]] * 2)
        self.assertEqual([c[c.index("--label") + 1] for c in creates], ["from-consumer"] * 2)
        first, second = creates[0][creates[0].index("--body") + 1], creates[1][creates[1].index("--body") + 1]
        self.assertIn("step failed", first)
        self.assertNotIn("skill skipped", first)
        self.assertIn("skill skipped", second)
        for body in (first, second):
            self.assertIn("project: " + self.repo.name, body)
            self.assertIn("echo: 9.8.7", body)
            self.assertIn("bundles: ", body)
            self.assertIn("runner ", body)  # the installed bundles with their versions
            self.assertIn("python: " + sys.version.split()[0], body)
            self.assertNotIn("not ours", body)
        self.assertIn("task: #42", first)
        self.assertNotIn("task:", second)
        self.assertIn(f"problem: {self.repo.name}#{a}", first)  # a retry after a crash finds the issue by it
        before = len(calls)
        self.assertEqual(problems.send("o/echo", root=self.repo), (0, "no echo problems to send"))
        self.assertEqual(problems.send("o/echo", yes=[a], root=self.repo)[0], -1)  # sent already
        self.assertEqual(len(calls), before)
        self.assertTrue(all(r["sent"] for r in problems.items(True, self.repo, echo=True)))

    def test_send_goes_out_only_for_the_ids_the_owner_read(self):
        problems = self._problems_module()
        a = problems.add("first", source="x", root=self.repo, echo=True)
        calls = self._fake_gh(problems)
        problems.send("o/echo", root=self.repo)  # the owner reads this preview
        late = problems.add("recorded after the preview", source="x", root=self.repo, echo=True)
        n, text = problems.send("o/echo", yes=[a], root=self.repo)
        self.assertEqual(n, 1)
        self.assertEqual([r["id"] for r in problems.unsent(self.repo)], [late])
        self.assertNotIn("after the preview", " ".join(" ".join(c) for c in calls))
        before = len(calls)
        n, text = problems.send("o/echo", yes=[late, 999], root=self.repo)  # one id never previewed: nothing goes
        self.assertEqual(n, -1)
        self.assertIn("#999", text)
        self.assertEqual(len(calls), before)
        self.assertEqual([r["id"] for r in problems.unsent(self.repo)], [late])

    def test_the_same_failure_of_two_tasks_is_one_issue_with_a_comment_on_it(self):
        problems = self._problems_module()
        a = problems.add("task #120 (work) resumed 47 min after its session went quiet, past its cache TTL 5m",
                         source="runner", task=120, root=self.repo, echo=True, kind="ttl-missed")
        b = problems.add("task #131 (work) resumed 12 min after its session went quiet, past its cache TTL 5m",
                         source="runner", task=131, root=self.repo, echo=True, kind="ttl-missed")
        rows = {r["id"]: r for r in problems.items(True, self.repo)}
        self.assertEqual(problems.issue(rows[a], self.repo)[0], problems.issue(rows[b], self.repo)[0])
        self.assertEqual(problems.issue(rows[a], self.repo)[0], "echo failure [runner]: ttl-missed")
        self.assertIn("task #131", problems.issue(rows[b], self.repo)[1])  # what varies is in the body
        calls = self._fake_gh(problems)
        self.assertEqual(problems.send("o/echo", yes=[a], root=self.repo)[0], 1)  # one consumer's report
        self.assertEqual(problems.send("o/echo", yes=[b], root=self.repo)[0], 1)  # another's: a comment on it
        self.assertEqual([c[1:3] for c in calls], [["issue", "list"], ["issue", "create"],
                                                   ["issue", "list"], ["issue", "comment"]])
        self.assertIn("task #131", calls[-1][calls[-1].index("--body") + 1])
        # without a kind the title is the text's first line, as before
        c = problems.add("by an agent: the pipeline lost a step", source="agent", root=self.repo, echo=True)
        self.assertEqual(problems.issue(problems.items(True, self.repo)[0], self.repo)[0],
                         "echo failure [agent]: by an agent: the pipeline lost a step")

    def test_two_sends_at_once_open_one_issue(self):
        problems = self._problems_module()
        a = problems.add("raced", source="x", root=self.repo, echo=True)
        second = []
        calls = self._fake_gh(problems, on_list=lambda: second.append(problems.send("o/echo", yes=[a],
                                                                                    root=self.repo)))
        self.assertEqual(problems.send("o/echo", yes=[a], root=self.repo)[0], 1)  # asks gh; meanwhile the other runs
        self.assertEqual([s[0] for s in second], [-1])  # it finds the problem taken: refused, no gh call of its own
        self.assertEqual(len([c for c in calls if c[1:3] == ["issue", "create"]]), 1)

    def test_yes_is_the_owners_a_terminal_or_the_agent_told_to_send(self):
        run = lambda env: subprocess.run([sys.executable, "_echo/echo.py", "run", "problems", "send", "--yes", "999"],
                                         cwd=self.repo, capture_output=True, text=True, encoding="utf-8",
                                         stdin=subprocess.DEVNULL, env=env, timeout=120)
        refused = run(self.env())
        self.assertEqual(refused.returncode, 1)
        self.assertIn("the owner's", refused.stdout)
        self.assertNotIn("not among", refused.stdout)  # it stopped before looking at the ids
        told = run({**self.env(), "ECHO_OWNER": "1"})  # told by the owner: on to the ids, 999 is none
        self.assertEqual(told.returncode, 1)
        self.assertIn("not among the unsent", told.stdout)

    def test_a_problem_closed_before_sending_is_not_sent(self):
        problems = self._problems_module()
        a = problems.add("closed first", source="x", root=self.repo, echo=True)
        problems.close([a], self.repo)
        self.assertEqual(problems.send("o/echo", root=self.repo), (0, "no echo problems to send"))
        self.assertEqual(problems.send("o/echo", yes=[a], root=self.repo)[0], -1)

    def test_a_known_issue_gets_a_comment_and_a_missing_label_is_left_out(self):
        problems = self._problems_module()
        a = problems.add("same failure", source="runner", root=self.repo, echo=True)
        title = problems.issue(problems.items(True, self.repo)[0], self.repo)[0]
        calls = self._fake_gh(problems, issues=["other", title])
        self.assertEqual(problems.send("o/echo", yes=[a], root=self.repo)[0], 1)
        self.assertEqual([c[1:3] for c in calls], [["issue", "list"], ["issue", "comment"]])
        self.assertIn("issues/51", calls[1][3])
        b = problems.add("a new failure", source="runner", root=self.repo, echo=True)
        calls = self._fake_gh(problems, no_label=True)
        self.assertEqual(problems.send("o/echo", yes=[b], root=self.repo)[0], 1)
        creates = [c for c in calls if c[1:3] == ["issue", "create"]]
        self.assertEqual(["--label" in c for c in creates], [True, False])

    def test_a_report_carries_no_paths_of_the_owner_and_no_secrets(self):
        problems = self._problems_module()
        token = "ghp_" + "a1B2c3D4e5" * 4
        text = (f"failed in {self.repo / 'x.py'} for {Path.home() / 'secret-dir' / 'a.txt'} "
                f"with {token} and password=hunter2 and Authorization: Bearer abcdefghijklmnop1234")
        gitbash = ""
        if Path.home().drive:  # Git Bash writes C:/Users/x as /c/Users/x
            gitbash = "/" + Path.home().drive[0].lower() + Path.home().as_posix()[2:]
            text += f" and {gitbash}/notes.txt"
        text += " token_limit: 5000"  # an ordinary word that looks like a secret's name is redacted too: accepted
        a = problems.add(text, source=f"run in {Path.home()}", root=self.repo, echo=True)
        title, body = problems.issue(problems.items(True, self.repo)[0], self.repo)
        for leaked in (str(self.repo), Path.home().as_posix(), str(Path.home()), gitbash, token, "hunter2",
                       "abcdefghijklmnop1234", "5000"):
            if leaked:
                self.assertNotIn(leaked, body + title)
        self.assertIn("<project>", body)
        self.assertIn("~", body)

    def test_the_repository_is_the_projects_to_choose(self):
        problems = self._problems_module()
        problems.add("x", source="runner", root=self.repo, echo=True)
        self.assertIn("on xacce/echo", problems.send(root=self.repo)[1])
        (self.repo / "_echo/config.json").write_text(json.dumps({"problems": {"echo_repo": "me/echo-fork"}}),
                                                     encoding="utf-8")
        self.assertIn("on me/echo-fork", problems.send(root=self.repo)[1])
        self.assertIn("on other/echo", problems.send("other/echo", root=self.repo)[1])

    def test_a_failed_send_keeps_the_records_to_send_again(self):
        problems = self._problems_module()
        a = problems.add("again", source="x", root=self.repo, echo=True)
        self._fake_gh(problems, outcome=subprocess.CompletedProcess([], 1, stdout="", stderr="no auth"))
        n, text = problems.send("o/echo", yes=[a], root=self.repo)
        self.assertEqual(n, -1)
        self.assertIn("no auth", text)
        self.assertEqual([r["text"] for r in problems.unsent(self.repo)], ["again"])

    def test_send_without_gh_says_so_and_keeps_the_records(self):
        problems = self._problems_module()
        a = problems.add("again", source="x", root=self.repo, echo=True)
        calls = self._fake_gh(problems, outcome=FileNotFoundError("gh"))
        n, text = problems.send("o/echo", yes=[a], root=self.repo)
        self.assertEqual((n, len(calls)), (-1, 1))
        self.assertIn("not installed", text)
        self.assertEqual([r["text"] for r in problems.unsent(self.repo)], ["again"])

    def test_a_problems_db_from_before_the_echo_mark_gets_its_columns(self):
        d = self.repo / "_echo/problems"
        d.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(d / "problems.db") as c:
            c.execute("CREATE TABLE problems (id INTEGER PRIMARY KEY, time TEXT NOT NULL, source TEXT NOT NULL, "
                      "task INTEGER, text TEXT NOT NULL, closed TEXT)")
            c.execute("INSERT INTO problems (time, source, text) VALUES ('t', 's', 'old')")
        got = json.loads(self.echo("problems", "list", "--json").stdout)
        self.assertEqual([(x["text"], x["echo"], x["sent"]) for x in got], [("old", 0, None)])


class HandInTests(RunnerRepo, unittest.TestCase):
    """Done only after the finish of a hand-in; a stop never loses one; survivors of a run are killed."""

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
        p.wait(timeout=60)
        self.assertEqual([self.task(t)["status"] for t in (1, 2)], ["done", "done"])
        self.assertIsNone(self.task(1)["handed_in"])
        events = self.events(1)
        self.assertLess(events.index("handed-in"), events.index("finishing"))
        self.assertLess(events.index("finishing"), events.index("done"))
        self.assertIn("handed_in", [e["event"] for e in json.loads(self.tasks("log", "1", "--json"))])

    def test_a_section_opening_at_done_opens_at_the_hand_in(self):
        """matt-flow's test wishes: opened at done, the finish sends the handed-in task back to read them."""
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

    def test_a_repeat_whose_session_is_gone_starts_fresh_with_the_whole_input(self):
        """Its session is no more where its backend keeps it (another machine): a resume would go on in an empty
        session with only the note; the task starts a fresh session, and prepare gives its whole input."""
        self.type_script("full", FULL_TYPE, hand_in=False)
        self.add("A", "--type", "full")
        self.tasks("release", "1")
        self.run_once()
        db = sqlite3.connect(self.repo / "_echo/tasks/tasks.db")
        with db:
            (chat,) = db.execute("SELECT chat FROM runs WHERE task=1").fetchone()
        db.close()
        Path(chat).unlink()  # script's chat is its log: gone as a session of another machine
        self.tasks("section", "1", "notes", "Rename the handler.")
        self.tasks("move", "1", "repeat")
        self.run_once()
        first, again = self.calls()
        self.assertEqual(again["resume"], "")
        self.assertNotEqual(again["session"], first["session"])
        self.assertIn("THE WHOLE INPUT", again["prompt"])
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
        got = json.loads(self.echo("problems", "list", "--json").stdout)
        self.assertEqual([(x["source"], x["task"], x["echo"]) for x in got], [("runner", 1, 0)])  # the project's type
        self.assertIn("task #1 was handed in, but its finish failed; it is blocked: the finish broke", got[0]["text"])

    def test_a_type_without_hand_in_keeps_the_old_order(self):
        """Its finish runs on a task at done, as before the hand-in: a finish gated on done still does its work."""
        self.type_script("gated", GATED_TYPE, hand_in=False)
        self.add("A", "--type", "gated")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.task(1)["status"], "done")
        self.assertEqual(self.task(1)["fields"]["finished"], 1)
        self.assertNotIn("handed-in", self.events(1))
        self.assertNotIn("handed_in", [e["event"] for e in json.loads(self.tasks("log", "1", "--json"))])

    def test_a_lingering_agent_is_stopped_after_its_hand_in_and_the_finish_runs(self):
        self.configure(handin_seconds=0.3)
        self.type_script("plain", "import sys; sys.stdin.read()", hand_in=True)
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
        self.echo("runner", "stop")  # its agent lingers: killed, its run interrupted before any finish
        p.wait(timeout=60)
        self.assertEqual(self.task(1)["status"], "work")
        self.assertNotIn("finishing", self.events(1))
        self.bg("--once").wait(timeout=60)
        self.assertIn("recover-handin", self.events(1))
        self.assertEqual(self.task(1)["status"], "done")
        self.assertEqual(self.task(1)["fields"]["finished"], 1)
        self.assertEqual(len(self.calls()), 1)  # no session again: the work was handed in

    def test_a_move_after_its_runner_died_is_a_hand_in_finished_on_the_next_start(self):
        self.type_script("plain", "import sys; sys.stdin.read()", hand_in=True)
        self.add("A", "--type", "plain")
        self.tasks("release", "1")
        self.tasks("move", "1", "work")
        self.echo("runner", "status")  # the runner's tables
        db = sqlite3.connect(self.repo / "_echo/tasks/tasks.db")
        with db:  # its runner died: the run is left open, its agent goes on
            rid = db.execute("INSERT INTO runs (task, backend, model, session, started, state) VALUES "
                             "(1, 'script', 'm', ?, '2026-01-01T00:00:00+00:00', 'running')",
                             ("ses_echo" + os.urandom(8).hex(),)).lastrowid
        db.close()
        agent = {**self.env(), "ECHO_TASK_SCOPE": "1", "ECHO_TASK_RUN": str(rid)}
        r = subprocess.run([sys.executable, "_echo/echo.py", "run", "tasks", "move", "1", "done"], cwd=self.repo,
                           capture_output=True, text=True, encoding="utf-8", env=agent, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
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
        self.echo("runner", "status")  # the runner's tables
        db = sqlite3.connect(self.repo / "_echo/tasks/tasks.db")
        with db:  # handed in long ago: its run is gone (log_days)
            db.execute("INSERT INTO handins VALUES (1, 41, '2026-01-01T00:00:00+00:00')")
        db.close()
        self.run_once()
        self.assertEqual(self.task(1)["status"], "blocked")
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        self.assertIn("its run 41 is gone", next(e["reason"] for e in log if e["event"] == "blocked"))
        self.assertEqual(self.calls(), [])

    def test_stop_kills_an_agent_process_that_left_its_tree_by_its_session(self):
        self.add("A", "--field", "mode=orphan")
        self.tasks("release", "1")
        p = self.runner_bg()
        mark = Path(str(self.agent_log) + ".orphan")
        self.wait(mark.exists, "the agent's process outside its tree")
        orphan = int(mark.read_text())
        self.addCleanup(lambda: self.alive(orphan) and os.kill(orphan, 9))
        self.assertTrue(self.alive(orphan))
        self.echo("runner", "stop")
        p.wait(timeout=60)
        self.wait(lambda: not self.alive(orphan), "the process of the session to be killed", seconds=10)

    def alive(self, pid: int) -> bool:
        if os.name == "nt":
            r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
            return f" {pid} " in r.stdout
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    def test_the_agent_of_a_stopped_run_changes_nothing(self):
        """The incident: `runner stop` interrupted a run, its agent survived and moved the task to done."""
        self.add("A", "--field", "mode=silent")
        self.tasks("release", "1")
        p = self.runner_bg()
        self.wait(lambda: self.calls(), "the agent to start")
        rid = self.status()["runs"][0]["run"]
        self.echo("runner", "stop")
        p.wait(timeout=60)
        self.assertIn("interrupted", self.events(1))
        survivor = {**self.env(), "ECHO_TASK_SCOPE": "1", "ECHO_TASK_RUN": str(rid)}
        for args in (("move", "1", "done"), ("section", "1", "result", "late"), ("backlog", "late idea")):
            r = subprocess.run([sys.executable, "_echo/echo.py", "run", "tasks", *args], cwd=self.repo,
                               capture_output=True, text=True, encoding="utf-8", env=survivor, timeout=60)
            self.assertNotEqual(r.returncode, 0, args)
            self.assertIn(f"run {rid} of task 1 is over", r.stderr)
        self.assertEqual(self.task(1)["status"], "work")
        self.assertIsNone(self.task(1)["handed_in"])
        self.tasks("move", "1", "done")  # a person, no run: moved as asked
        self.assertEqual(self.task(1)["status"], "done")

    def test_a_start_kills_a_survivor_of_a_dead_runners_run_by_its_session(self):
        """A dead runner's open run: its survivor dies, though the lookup is slow (a CIM query without psutil) and the
        task resumes its session at once; the resumed agent's process of the session lives, and so does a process
        that only names the session's transcript."""
        self.add("A", "--field", "mode=resumed")
        self.tasks("release", "1")
        self.tasks("move", "1", "work")
        self.echo("runner", "status")  # the runner's tables
        session = "ses_echo" + os.urandom(8).hex()
        survivor = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", "--session", session])
        reader = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)",
                                   str(self.tmp / ".claude/projects/p" / f"{session}.jsonl")])
        for proc in (survivor, reader):
            self.addCleanup(lambda p=proc: p.poll() is None and p.kill())
        db = sqlite3.connect(self.repo / "_echo/tasks/tasks.db")
        with db:  # a run left open: its runner died, its agent's process left the tree it killed
            db.execute("INSERT INTO runs (task, backend, model, session, started, state) "
                       "VALUES (1, 'script', ?, ?, '2026-01-01T00:00:00+00:00', 'running')", (str(self.agent), session))
        db.close()
        scripts = self.repo / "_echo/scripts"
        code = f"""import sys, time
sys.path[:0] = [{str(scripts)!r}, {str(scripts.parent)!r}]
from pathlib import Path
from tasks_lib.store import Store
from runner_lib import procs
from runner_lib.loop import Runner
real = procs.of_session
procs.of_session = lambda s: (time.sleep(1.5), real(s))[1]  # slower than the resume
root = Path({str(self.repo)!r})
sys.exit(Runner(root, Store(root), {{"poll_seconds": 0.2}}).run(once=True))
"""
        p = subprocess.run([sys.executable, "-c", code], cwd=self.repo, capture_output=True, text=True, env=self.env(),
                           timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr)
        mark = Path(str(self.agent_log) + ".orphan")
        resumed = int(mark.read_text())
        self.addCleanup(lambda: self.alive(resumed) and os.kill(resumed, 9))
        self.assertEqual([c["resume"] for c in self.calls()], [session])
        self.assertEqual(self.task(1)["status"], "done")
        survivor.wait(timeout=30)
        self.assertTrue(self.alive(resumed))
        self.assertIsNone(reader.poll())


if __name__ == "__main__":
    unittest.main()


class ServicesTests(unittest.TestCase):
    """services.d: the runner starts a bundle's long process, starts it again a minute after it ended, stops it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.echo = Path(tmp.name).resolve() / "_echo"
        (self.echo / "scripts/services.d").mkdir(parents=True)
        (self.echo / "scripts/svc.py").write_text(
            "import sys, time\nprint('up', sys.argv[1], flush=True)\nif sys.argv[1] == 'wait': time.sleep(60)\n",
            encoding="utf-8")
        (self.echo / "scripts/services.d/a.json").write_text(json.dumps(
            {"long": {"script": "scripts/svc.py", "args": ["wait"]}, "short": {"script": "scripts/svc.py",
                                                                              "args": ["go"]}}), encoding="utf-8")
        (self.echo / "scripts/services.d/bad.json").write_text("not json", encoding="utf-8")
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "services_unit", SOURCE / "bundles/runner/files/scripts/runner_lib/services.py")
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.events = []

    def test_started_restarted_after_a_minute_and_stopped(self):
        s = self.mod.Services(self.echo.parent, self.echo, self.echo, dict(os.environ),
                              lambda kind, **f: self.events.append((kind, f.get("name"))))
        self.assertEqual(sorted(s.items), ["long", "short"])
        s.check()
        self.assertEqual(sorted(self.events), [("service-started", "long"), ("service-started", "short")])
        s.items["short"].proc.wait(30)
        self.events.clear()
        s.check()
        self.assertEqual(self.events, [("service-ended", "short")])  # not again within a minute
        s.items["short"].began -= self.mod.RESTART_SECONDS
        s.check()
        self.assertEqual(self.events[-1], ("service-started", "short"))
        s.items["short"].proc.wait(30)
        s.stop()
        self.assertEqual(s.items["long"].proc, None)
        self.assertIn(("service-stopped", "long"), self.events)
        self.assertEqual((self.echo / "service-short.log").read_text(encoding="utf-8"), "up go\nup go\n")
