import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from echo import testkit
from echo.testkit import STAND_COMMANDS, TestCase, module, stand_in

SOURCE = Path(__file__).resolve().parents[1]  # the unit's sources
CLIENT = "_echo/client/echo.py"
TESTS = {"unit": "tests", "perma": "_echo/tests/perma_red.json",
         "base": "_echo/data/tests/owners/base.json"}  # what tests_info() answers with a test adapter


def git(repo, *args) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr}")
    return r.stdout.strip()


def tags(*names):
    """Tags of the tests adapter (`@tags` as tests-python reads it), as a decorator on a class or method."""
    return lambda item: item


# gh stand-in: keeps PRs in a state file; `pr merge` really merges the branch into its base on origin (a merge commit).
FAKE_GH = """import json, os, subprocess, sys
args = sys.argv[1:]
path = os.environ["FAKE_GH_STATE"]
state = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\\n")
if args[:2] == ["auth", "token"]:
    print("tok-" + args[3]); sys.exit(0)
with open(os.environ["FAKE_GH_LOG"] + ".tokens", "a", encoding="utf-8") as f:
    f.write(json.dumps(os.environ.get("GH_TOKEN")) + "\\n")
def g(*a):
    subprocess.run(["git", "-C", os.environ["FAKE_GH_CLONE"], *a], check=True, capture_output=True)
if args[:2] == ["pr", "view"] and args[2].startswith("https://"):
    pr = next(p for p in state.values() if p["url"] == args[2])
    head = next(h for h, p in state.items() if p["url"] == args[2])
    print(json.dumps({"state": pr["state"], "mergeCommit": {"oid": pr["merge"]} if pr.get("merge") else None,
                      "headRefName": head, "headRefOid": pr.get("head_commit")}))
elif args[:2] == ["pr", "view"]:
    pr = state.get(args[2])
    if not pr or pr["state"] != "OPEN":
        print("no pull requests found", file=sys.stderr); sys.exit(1)
    print(json.dumps({"url": pr["url"], "state": "OPEN"}))
elif args[:2] == ["pr", "create"]:
    head, base = args[args.index("--head") + 1], args[args.index("--base") + 1]
    state[head] = {"url": "https://example.test/pr/" + head, "base": base, "state": "OPEN"}
    print(state[head]["url"])
elif args[:2] == ["pr", "merge"]:
    head = next(h for h, p in state.items() if p["url"] == args[2])
    base = state[head]["base"]
    g("fetch", "-q", "origin")
    tip = subprocess.run(["git", "-C", os.environ["FAKE_GH_CLONE"], "rev-parse", "origin/" + head],
                         capture_output=True, text=True).stdout.strip()
    state[head]["head_commit"] = tip  # what the branch's head was when it went in
    if "--match-head-commit" in args and tip != args[args.index("--match-head-commit") + 1]:
        sys.exit("GraphQL: Head branch was modified. Review and try the merge again.")
    if "--merge" not in args:
        sys.exit("the stand-in merges with a merge commit only: --merge expected")
    if "--delete-branch" in args:  # gh 2.104 removes a worktree holding the branch: matt-flow never asks for it
        sys.exit("--delete-branch: matt-flow deletes merged branches itself")
    g("checkout", "-q", "-B", base, "origin/" + base)
    message = "Merge " + head + " into " + base
    if "--body" in args:
        message += "\\n\\n" + args[args.index("--body") + 1]
    g("merge", "-q", "--no-ff", "-m", message, "origin/" + head)
    g("push", "-q", "origin", base)
    state[head]["state"] = "MERGED"
    state[head]["merge"] = subprocess.run(["git", "-C", os.environ["FAKE_GH_CLONE"], "rev-parse", "HEAD"],
                                          capture_output=True, text=True).stdout.strip()
json.dump(state, open(path, "w", encoding="utf-8"))
"""

# Agent stand-in (backend `script`): works by the task's type; logs what it was given.
FAKE_AGENT = """import json, os, subprocess, sys
prompt = sys.stdin.read()
tid = os.environ["ECHO_TASK_SCOPE"]
def _runner():
    global _RUN
    try:
        if _RUN is not None:
            return _RUN
    except NameError:
        _RUN = None
    if "api" not in globals() or getattr(api, "dispatch", None) is None:
        return None
    try:
        rt = getattr(api, "_rt", None)
        if rt is None:
            return None
        cwd, root = os.path.realpath(os.getcwd()), os.path.realpath(str(rt.root))
        if os.path.normcase(cwd) == os.path.normcase(root):
            _RUN = (api, rt)
        elif getattr(api, "scope", None) is not None:
            scope = api.scope(cwd)
            import atexit
            atexit.register(scope.close)
            _RUN = (api, scope)
    except Exception:
        _RUN = None
    return _RUN
def echo(*a, check=False):
    target = _runner()
    if target is None:
        r = subprocess.run([sys.executable, "_echo/client/echo.py", *a], capture_output=True, text=True, encoding="utf-8")
    else:
        import contextlib, io, types
        owner, rt = target
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = owner.dispatch(list(a), runtime=rt) or 0
        except BaseException as e:
            err.write(str(e)); code = 1
        r = types.SimpleNamespace(returncode=code, stdout=out.getvalue(), stderr=err.getvalue())
    if check and r.returncode:
        sys.exit(r.stdout + r.stderr)
    return r.stdout
def tasks(*a):
    return echo("tasks", *a)
def commit(name, text):
    with open(name, "a", encoding="utf-8") as f:
        f.write(text + "\\n")
    subprocess.run(["git", "add", name], check=True)
    subprocess.run(["git", "commit", "-q", "-m", name + ": " + text], check=True)
t = json.loads(tasks("show", tid, "--json"))
with open(os.environ["AGENT_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"task": int(tid), "type": t["type"], "resume": bool(os.environ["ECHO_AGENT_RESUME"]),
                        "cwd": os.getcwd(), "build": os.environ.get("ECHO_BUILD"), "prompt": prompt}) + "\\n")
if t["type"] == "work":
    if not os.environ["ECHO_AGENT_RESUME"]:
        commit("task" + tid + ".txt", "work")
        if t["title"] == "Login API":
            tasks("finding", tid, "the session cache is global")
        if t["title"] == "Login form":
            open("left.txt", "w", encoding="utf-8").write("not committed\\n")
    elif "uncommitted changes" in prompt:
        subprocess.run(["git", "add", "left.txt"], check=True)
        subprocess.run(["git", "commit", "-q", "-m", "left.txt"], check=True)
    elif "matt-flow pick" in prompt:
        echo("matt-flow", "pick", tid, "fake:b1", check=True)
    elif "test wishes" in prompt:
        commit("test_task" + tid + ".txt", "test")
    else:
        commit("task" + tid + ".txt", "changed after the notes")
    tasks("section", tid, "result", "made " + t["title"])
elif t["type"] == "owner-check":
    first = t["fields"].get("rounds", 0) == 0 and "Login API" in t["title"]
    tasks("section", tid, "opinion", "CHANGES\\nI'd rather name the handler login." if first else "OK")
elif t["type"] == "chain-end" and os.environ.get("FAKE_DEV_CONFLICT"):  # meanwhile dev gets its own task1.txt
    clone = os.environ["FAKE_GH_CLONE"]
    def g(*a):
        subprocess.run(["git", "-C", clone, *a], check=True, capture_output=True)
    g("fetch", "-q", "origin")
    g("checkout", "-q", "-B", "main", "origin/main")
    with open(os.path.join(clone, "task1.txt"), "w", encoding="utf-8") as f:
        f.write("dev's line\\n")
    g("add", "task1.txt")
    g("commit", "-q", "-m", "dev's task1.txt")
    g("push", "-q", "origin", "main")
elif t["type"] == "merge-dev":
    merging = subprocess.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], capture_output=True).returncode == 0
    if merging:  # both sides kept
        with open("task1.txt", "w", encoding="utf-8") as f:
            f.write("work\\ndev's line\\n")
        subprocess.run(["git", "add", "task1.txt"], check=True)
        subprocess.run(["git", "commit", "-q", "--no-edit"], check=True)
    tasks("section", tid, "result", "resolved task1.txt, both sides" if merging else "merged cleanly")
tasks("move", tid, "done")
"""

# A handler of matt-flow:merged-dev in the project's own unit: writes what it was given.
ON_MERGED = """import os


def on_merged(api, payload):
    with open(os.environ["MERGED_LOG"], "a", encoding="utf-8") as f:
        f.write(payload["chain"] + " " + payload["commit"] + "\\n")
"""

# Cheap-model stand-in for choosing findings: keeps the first one.
PICK = """import os, sys
if os.listdir("."):  # the picker runs in an empty folder, away from the project
    sys.exit(1)
print(sys.stdin.read().split("<notes>\\n")[1].split("- ")[1].splitlines()[0])
"""

# Local command standing in for any unit command the flow calls in process or by the client.
PROBE = """import os, subprocess, sys

VARIANT = "main"


def run(api, argv):
    if argv[:1] == ["refuse"]:
        raise api.Refused("local:probe", [("local:no", "not allowed")])
    if argv[:1] == ["error"]:
        raise api.EchoError("boom")
    if argv[:1] == ["crash"]:
        raise RuntimeError("broken")
    if argv[:1] == ["code"]:
        return 3
    print(f"root={api.project.root}")
    print(f"err root={api.project.root}", file=sys.stderr)
    print(f"env={os.environ.get('PROBE_VALUE', '')}; scope={os.environ.get('ECHO_TASK_SCOPE', '')}")
    print(f"variant={VARIANT}; scheme={api.of('versions').settings['scheme']}")
    if argv[:1] == ["child"]:
        subprocess.run([sys.executable, "-c",
                        "import sys; print('child out'); print('child err', file=sys.stderr)"], check=True)
    return 0
"""


# no automatic gc or maintenance in the test projects: each started a git process after many commands
QUIET_GIT = (("gc.auto", "0"), ("maintenance.auto", "false"))
STEP_SECONDS = 120  # one command of the client: a step, a plan, a move (several git and client processes)
RUN_SECONDS = 600  # a `runner start --once` of a whole chain: some 10 tasks, each a session and its steps


class EndToEnd(TestCase):
    """A project with matt-flow and the runner (testkit), its origin and a clone; the fake agent and gh."""
    # the project's dev branch (pr's setting dev); chains start from it and end in it. develop: a dev branch ahead of
    # main; main as dev: one sync runs with it (MattFlowHumanCheckTests)
    DEV = "main"

    def setUp(self):
        self.p = self.project(units=["matt-flow", "runner"], files={"_echo/local/src/hooks.py": ON_MERGED})
        self.agent, self.pick = stand_in(self.p, "agent", FAKE_AGENT), stand_in(self.p, "pick", PICK)  # committed below
        testkit.stand_registry(self.p, {**dict.fromkeys(("low", "medium", "high", "review"), self.agent),
                                        "text": self.pick}, ["matt-flow"], in_process=True)
        self.tmp = self.p.tmp
        self.repo = self.p.root
        (self.tmp / "gh.py").write_text(FAKE_GH, encoding="utf-8")
        self.p.local(self.local())
        self.origin, self.clone = self.tmp / "origin.git", self.tmp / "clone"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        for k, v in QUIET_GIT:
            git(self.origin, "config", k, v)
        for k, v in (("core.autocrlf", "false"), *QUIET_GIT):
            git(self.repo, "config", k, v)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "the project's unit")
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "push", "-q", "-u", "origin", "main")
        git(self.repo, "remote", "set-head", "origin", "main")
        if self.DEV != "main":  # the dev branch is ahead of main: a chain made from main would miss its file
            git(self.repo, "switch", "-q", "-c", self.DEV)
            (self.repo / "dev-only.txt").write_text("x\n", encoding="utf-8")
            git(self.repo, "add", "dev-only.txt")
            git(self.repo, "commit", "-q", "-m", "dev")
            git(self.repo, "push", "-q", "origin", self.DEV)
            git(self.repo, "switch", "-q", "main")
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.clone)], check=True)
        for k, v in (("user.email", "t@t"), ("user.name", "t"), *QUIET_GIT):
            git(self.clone, "config", k, v)
        self.agent_log = self.tmp / "agent.jsonl"
        self.gh_log = self.tmp / "gh.jsonl"

    def local(self, slots: int = 3, dev: str | None = None) -> dict:
        """The project's own unit: what it requires, how it configures them, its handler of merged-dev."""
        dev = dev or self.DEV
        return {"requires": {"matt-flow": ">=1", "runner": ">=1"}, "commands": STAND_COMMANDS,
                "configure": {
                    "slots": {"count": slots},
                    "pr": {"gh_user": "owner", **({"dev": dev, "staging": "no-such-staging"} if dev != "main" else {})},
                    "runner": {"poll_seconds": 0.01}},
                "contrib": {"matt-flow:merged-dev": [{"id": "log", "run": "hooks:on_merged"}]}}

    def reconfigure(self, message: str, **kw) -> None:
        """The project's unit configured again (slots, dev), committed."""
        self.p.local(self.local(**kw))
        git(self.repo, "commit", "-q", "-am", message)

    def env(self) -> dict:
        return self.p.env(AGENT_LOG=str(self.agent_log), ECHO_GH=str(self.tmp / "gh.py"),
                          FAKE_GH_LOG=str(self.gh_log), FAKE_GH_STATE=str(self.tmp / "gh.json"),
                          FAKE_GH_CLONE=str(self.clone), MERGED_LOG=str(self.tmp / "merged.log"))

    def client(self, *args, input=None, env=None, timeout=STEP_SECONDS) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, CLIENT, *args], cwd=self.repo, input=input, capture_output=True,
                              text=True, encoding="utf-8", env={**self.env(), **(env or {})}, timeout=timeout)

    def run_echo(self, *args, timeout=STEP_SECONDS) -> str:
        r = self.client(*args, timeout=timeout)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def task(self, tid: int) -> dict:
        return json.loads(self.run_echo("tasks", "show", str(tid), "--json"))

    def tasks(self, ids) -> dict[int, dict]:
        """The tasks `ids` by id, from one `tasks list --json` call."""
        found = {t["id"]: t for t in json.loads(self.run_echo("tasks", "list", "--json"))}
        return {t: found[t] for t in ids}

    def step(self, step: str, tid: int, fails: bool = False):
        """The type's prepare or finish of task `tid`, as the runner calls it. fails: a prepare's block (its reason)
        or a finish's failure (its error text)."""
        r = self.client("matt-flow", "step", step, input=json.dumps({"task": self.task(tid)}))
        if fails and step == "finish":
            self.assertNotEqual(r.returncode, 0, r.stdout)
            return r.stderr
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        got = json.loads(r.stdout) if step == "prepare" else None
        if step == "prepare":
            self.assertEqual("block" in got, fails, got)
            return got["block"] if fails else got
        return got

    def script_turn(self, tid: int) -> None:
        """The script session prepare gave the task, as the runner runs it: its wait cleared, then handed in."""
        self.run_echo("tasks", "field", str(tid), "retry", "--remove")
        self.hand_in(tid)

    def runs(self):
        """The runner's table of runs (tasks' Runs), in this process; closed by the caller."""
        store = module("tasks.store").Store(self.p.api("matt-flow"), scoped=False)
        return store, module("tasks.runs").Runs(store)

    def hand_in(self, tid: int) -> None:
        """Task `tid` handed in by the agent of its run, its finish, then done if the finish left it in work: as the
        runner does it."""
        self.run_echo("tasks", "move", str(tid), "work")
        store, runs = self.runs()
        try:
            rid = runs.add_run(tid, backend="script")
        finally:
            store.close()
        r = self.client("tasks", "move", str(tid), "done", env={"ECHO_TASK_SCOPE": str(tid), "ECHO_TASK_RUN": str(rid)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.task(tid)["status"], self.task(tid)["handed_in"]["run"]), ("work", rid))
        store, runs = self.runs()
        try:
            runs.end_run(rid, "ended", 0)
        finally:
            store.close()
        self.step("finish", tid)
        if self.task(tid)["status"] == "work" and self.task(tid)["handed_in"]:
            self.run_echo("tasks", "move", str(tid), "done")

    def push_to(self, branch: str, name: str, text: str) -> None:
        """A commit on origin's `branch` (through the clone): dev moving on, or the chain's branch."""
        git(self.clone, "fetch", "-q", "origin")
        git(self.clone, "checkout", "-q", "-B", branch, f"origin/{branch}")
        (self.clone / name).parent.mkdir(parents=True, exist_ok=True)
        (self.clone / name).write_text(text, encoding="utf-8")
        git(self.clone, "add", name)
        git(self.clone, "commit", "-q", "-m", name)
        git(self.clone, "push", "-q", "origin", branch)

    def runner_running(self, tid: int, on: bool) -> None:
        """A session of task `tid` running in the runner, or ended."""
        store, runs = self.runs()
        try:
            if on:
                runs.add_run(tid, backend="script")
            else:
                for r in runs.open_runs():
                    if r["task"] == tid:
                        runs.end_run(r["id"], "ended", 0)
        finally:
            store.close()

    def runner_logs(self, tail: int = 3000) -> str:
        """The runner's client records and finish logs of this project, each's tail: a failed session's cause, which
        the temporary project takes with it once the test ends."""
        logs = self.repo / ".git" / "echo" / "data" / "runner" / "logs"
        parts = []
        for path in sorted(logs.glob("*.client.jsonl")) + sorted(logs.glob("*.finish.log")):
            text = path.read_text(encoding="utf-8", errors="replace").strip()
            if text:
                parts.append(f"--- {path.name}\n{text[-tail:]}")
        return "\n".join(parts)

    def ancestor(self, where: Path, ref: str, commit: str) -> bool:
        return subprocess.run(["git", "-C", str(where), "merge-base", "--is-ancestor", commit, ref]).returncode == 0

    def merge_count(self, where: Path, ref: str) -> int:
        out = subprocess.run(["git", "-C", str(where), "rev-list", "--merges", "--count", ref], capture_output=True,
                             text=True).stdout
        return int(out or 0)

    def plan_one(self) -> None:
        """A chain of one task: work 1, check 2, tests 3, end 4, merge 5, post-merge-tests 6, land 7; a sync is 8."""
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "login", "unit": "u", "tasks": [{"key": "api", "title": "Login API",
                                                                         "model_tag": "medium", "body": "x"}]}),
                        encoding="utf-8")
        self.run_echo("matt-flow", "plan", str(plan))
        self.run_echo("tasks", "release", "5")


class MattFlowTests(EndToEnd):
    DEV = "develop"
    tags = ("cpu-low", "disk-low")

    def test_untagged_work_waits_before_booking_a_slot_or_selecting_findings(self):
        self.plan_one()
        api = self.p.api("runner")
        loop = module("runner.loop")
        with loop.Store(api, scoped=False) as store:
            store.finding(2, "Check the upstream change.")  # from another task of the chain
            store.field(1, "model_tag", remove=True)
            runner = loop.Runner(api, store, api.settings, out=io.StringIO())
            with mock.patch.object(runner, "step", wraps=runner.step) as step:
                runner.take()
                step.assert_not_called()
            task = store.get(1)
            self.assertEqual(task["status"], "open")
            self.assertNotIn("slot", task["fields"])
            self.assertNotIn("findings_selected", task["fields"])
            self.assertIn("--model-tag", runner.waiting[1][0])

    def test_chain_from_plan_to_dev(self):
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "login", "title": "Login", "unit": "one endpoint or form", "tasks": [
            {"key": "form", "title": "Login form", "model_tag": "low", "body": "A form that posts.", "after": ["api"]},
            {"key": "api", "title": "Login API", "model_tag": "medium", "body": "POST /login.",
             "test_wishes": "An empty password."},
        ]}), encoding="utf-8")
        made = json.loads(self.run_echo("matt-flow", "plan", str(plan)))
        self.assertEqual(made["tasks"], {"api": {"work": 1, "check": 2, "tests": 3},
                                         "form": {"work": 4, "check": 5, "tests": 6}})
        self.assertEqual((made["chain"], made["end"], made["merge"], made["post_merge"], made["land"]),
                         ("chain/login", 7, 8, 9, 10))
        self.assertEqual(made["release"], "python _echo/client/echo.py tasks release 10")  # land: the chain's root
        self.assertNotIn("slow", made)  # no tests-slow task: the chain's end depends on every tests task
        got = self.tasks(range(1, 11))  # one CLI read of every task
        self.assertEqual([got[t]["deps"] for t in (2, 3, 4, 7, 8, 9, 10)],  # work, its check, then its tests
                         [[1], [2], [3], [3, 6], [7], [8], [9]])
        self.assertEqual([got[t]["fields"]["check"] for t in (1, 3, 4, 6)], [2, 2, 5, 5])
        self.assertEqual((got[8]["type"], got[8]["fields"]["model_tag"]), ("merge-dev", "high"))
        self.assertEqual([got[t]["type"] for t in (9, 10)], ["post-merge-tests", "land"])
        self.assertEqual([{k: got[t]["fields"].get(k) for k in ("merge", "model_tag", "agent_tags")} for t in (9, 10)],
                         [{"merge": 8, "model_tag": None, "agent_tags": ["matt-flow"]}] * 2)  # modelless command
        self.assertEqual({k: got[8]["fields"][k] for k in ("post_merge", "land")}, {"post_merge": 9, "land": 10})
        self.assertEqual(got[2]["fields"]["ttl"], "5m")
        self.assertEqual([got[t]["fields"]["model_tag"] for t in (1, 2, 4, 5, 7)],
                         ["medium", "review", "low", "review", "medium"])
        self.assertEqual(got[3]["fields"]["agent_tags"], ["matt-flow"])
        self.assertNotIn("model_tag", got[3]["fields"])
        for t in (1, 4, 7):  # the unit goes into each work task and the chain's end
            self.assertEqual([x["text"] for x in got[t]["sections"] if x["name"] == "unit"],
                             ["one endpoint or form"])
        self.assertEqual([got[t]["type"] for t in (2, 5)], ["owner-check", "owner-check"])
        self.run_echo("tasks", "release", "10")
        released = self.tasks((8, 9, 10))
        self.assertEqual([released[t]["exclusive"]["keys"] for t in (8, 9, 10)],  # out of draft: they claim
                         [["dev"]] * 3)  # their types' exclusive: one merge into dev at a time
        log = self.run_echo("runner", "start", "--once", timeout=RUN_SECONDS)

        got = self.tasks(range(1, 11))
        statuses = {t: got[t]["status"] for t in got}
        if statuses != dict.fromkeys(range(1, 11), "done"):
            log += "\n" + self.runner_logs()  # a session that failed says why
        self.assertEqual(statuses, dict.fromkeys(range(1, 11), "done"), log)
        for tid in (1, 7):  # the incident (2026-12-10): a work and the chain's end are done only after their finish
            events = [e["event"] for e in json.loads(self.run_echo("runner", "log", "--task", str(tid), "--json"))]
            last = len(events) - 1 - events[::-1].index("handed-in")  # its last hand-in: the one that passed
            self.assertLess(events.index("finishing", last), events.index("done", last), tid)
            self.assertIn("handed_in", [e["event"] for e in json.loads(self.run_echo("tasks", "log", str(tid), "--json"))])
            self.assertIsNone(got[tid]["handed_in"])
        calls = [json.loads(l) for l in self.agent_log.read_text(encoding="utf-8").splitlines()]
        # the tests (3, 6), the tests after the merge (9) and the landing (10) run no model; the check (2) asks for
        # changes, the tests run and the work gets one answer, the check reviews the changed work again
        self.assertEqual([(c["task"], c["resume"]) for c in calls],
                         [(1, False), (1, True), (2, False), (1, True), (2, False), (4, False), (4, True),
                          (5, False), (7, False)])  # merge-dev (8): a clean merge, the script's, no agent
        self.assertIn("no conflicts", got[8]["fields"]["mechanical"])
        w1 = [c for c in calls if c["task"] == 1]
        self.assertIn("An empty password.", w1[1]["prompt"])
        self.assertIn("asks for changes:\nI'd rather name the handler login.", w1[2]["prompt"])  # one answer:
        self.assertIn("The automatic system also ran your tests: they pass.", w1[2]["prompt"])  # the check's, the tests'
        self.assertNotIn("answer", [x["name"] for x in got[1]["sections"]])  # answered: it went once the work passed
        self.assertEqual(len({c["cwd"] for c in w1}), 1)  # the same slot all along
        self.assertIn("the session cache is global", calls[5]["prompt"])
        self.assertIn(".gitignore", calls[6]["prompt"])  # the uncommitted file went back to the agent
        self.assertNotIn("commit", [s["name"] for s in got[4]["sections"]])  # and the note went once it passed
        for c in calls:
            if c["type"] == "work":
                for word in ("critic", "review", "acceptance"):
                    self.assertNotIn(word, c["prompt"].lower())
        self.assertIn("Do not run the test suite", calls[0]["prompt"])

        gh = [json.loads(l) for l in self.gh_log.read_text(encoding="utf-8").splitlines()]
        creates = [(a[a.index("--head") + 1], a[a.index("--base") + 1]) for a in gh if a[:2] == ["pr", "create"]]
        self.assertEqual(creates, [("task/1", "chain/login"), ("task/4", "chain/login"), ("chain/login", self.DEV)])
        merges = [a for a in gh if a[:2] == ["pr", "merge"]]
        self.assertEqual(len(merges), 3)
        self.assertEqual([m[3] for m in merges], ["--merge"] * 3)  # no squash, a work PR and the chain one alike
        chain_into_dev = merges[-1]
        self.assertEqual(chain_into_dev[2], "https://example.test/pr/chain/login")  # the chain into dev
        self.assertNotIn("--squash", chain_into_dev)
        self.assertIn("--match-head-commit", chain_into_dev)  # only the commit tested lands
        self.assertNotIn("--delete-branch", chain_into_dev)  # the steps after the merge delete the branch
        self.assertEqual(chain_into_dev[chain_into_dev.index("--body") + 1],
                         "Merged by the script, no agent:\nno conflicts")  # merge-dev's result in the merge commit
        self.assertEqual([a for a in merges[0][3:] + merges[1][3:] if a.startswith("--")],
                         ["--merge"] * 2)  # a work PR: no head to match, no body, no gh deletion
        state = json.loads((self.tmp / "gh.json").read_text(encoding="utf-8"))
        chain_head = state["chain/login"]["head_commit"]  # the chain's head when it went in
        self.assertEqual(chain_head, chain_into_dev[chain_into_dev.index("--match-head-commit") + 1])
        self.assertTrue(self.ancestor(self.origin, self.DEV, chain_head))  # git knows the chain is in dev
        self.assertEqual(self.merge_count(self.origin, self.DEV), 3)  # each PR left a merge commit behind
        tokens = Path(str(self.gh_log) + ".tokens").read_text(encoding="utf-8").splitlines()
        self.assertEqual(set(map(json.loads, tokens)), {"tok-owner"})  # pr view, create, merge: as the project's account
        files = subprocess.run(["git", "-C", str(self.origin), "ls-tree", "--name-only", self.DEV],
                               capture_output=True, text=True).stdout.split()
        self.assertTrue({"task1.txt", "test_task1.txt", "task4.txt"} <= set(files))
        self.assertEqual("dev-only.txt" in files, self.DEV != "main")
        self.assertEqual((got[2]["fields"]["rounds"], got[2]["fields"]["changes"]), (2, 1))
        self.assertEqual(got[1]["fields"]["merged"], True)
        heads = subprocess.run(["git", "-C", str(self.origin), "branch", "--list", "chain/*"], capture_output=True,
                               text=True).stdout
        self.assertEqual(heads.strip(), "")  # merged into dev: the chain's branch goes
        dev = subprocess.run(["git", "-C", str(self.origin), "rev-parse", self.DEV], capture_output=True,
                             text=True).stdout.strip()
        self.assertEqual((self.tmp / "merged.log").read_text(encoding="utf-8").split(), ["chain/login", dev])
        self.assertEqual(got[10]["fields"]["fired"], dev)  # land keeps the steps after the merge
        self.assertEqual((got[8]["fields"]["merged"], "slot" in got[8]["fields"]), (True, False))


class MattFlowHumanCheckTests(EndToEnd):
    """main as the dev branch: the sync."""

    def test_sync_with_main_as_dev(self):  # MattFlowSyncTests' with develop; dev is the main branch here
        MattFlowSyncTests.test_sync_pulls_dev_into_the_chain_and_its_tasks_in_progress(self)


class MattFlowSyncTests(EndToEnd):
    """tasks chain sync: dev into the chain and into its tasks' branches."""
    DEV = "develop"

    def test_sync_pulls_dev_into_the_chain_and_its_tasks_in_progress(self):
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "login", "unit": "u", "tasks": [{"key": "api", "title": "Login API",
                                                                         "model_tag": "medium", "body": "x"}]}),
                        encoding="utf-8")
        self.run_echo("matt-flow", "plan", str(plan))  # work 1, tests 2, check 3, end 4, merge 5, post 6, land 7
        self.run_echo("tasks", "release", "5")
        mine = Path(self.step("prepare", 1)["cwd"])  # task 1 in progress: its slot on task/1
        (mine / "shared.txt").write_text("task\n", encoding="utf-8")
        git(mine, "add", "shared.txt")
        git(mine, "commit", "-q", "-m", "work")
        self.push_to("chain/login", "note.txt", "the chain's own change\n")
        self.push_to(self.DEV, "shared.txt", "dev\n")  # dev moves on, against the task's change

        self.runner_running(1, True)  # a step of the chain still runs: the sync waits for it
        self.assertIn("suspended for sync #8", self.run_echo("tasks", "chain", "1", "sync"))
        self.assertEqual(self.task(1)["suspended"], [5])
        self.assertEqual(self.step("prepare", 8), {"wait": "chain #5: #1 still running its step"})
        self.runner_running(1, False)
        prep = self.step("prepare", 8)  # the script: the chain's branch merges, task/1 conflicts in shared.txt
        cwd = Path(prep["cwd"])
        self.assertEqual(prep["agent_tags"], ["matt-flow"])
        self.assertEqual(self.task(8)["fields"]["resolved_by"], 9)
        spawned = self.task(9)
        self.assertEqual((spawned["type"], spawned["status"], spawned["fields"]["spawned_by"]), ("sync", "open", 8))
        self.assertEqual(self.task(1)["sync"], {"5": 9})  # the chain waits for the spawned sync
        plan = next(s["text"] for s in spawned["sections"] if s["name"] == "merge plan")
        self.assertIn(f"- task/1 ({mine}): shared.txt", plan)
        self.assertNotIn("chain/login (", plan)
        self.script_turn(8)  # its finish leaves the rest to #9
        self.assertEqual((self.task(8)["status"], self.task(1)["suspended"]), ("done", [5]))
        prep = self.step("prepare", 9)
        self.assertEqual(Path(prep["cwd"]), cwd)  # the folder the script merged in
        self.assertIn(f"with dev (origin/{self.DEV})", prep["input"])
        self.assertIn(f"- chain/login in {cwd}", prep["input"])
        self.assertIn(f"- task/1 in {mine} (task #1, still in progress)", prep["input"])
        self.assertIn("## merge plan", prep["input"])
        self.hand_in(9)  # the merge half done: back to its agent
        sync = self.task(9)
        self.assertEqual(sync["status"], "repeat")
        self.assertIn("the merge is not finished", next(s["text"] for s in sync["sections"] if s["name"] == "sync"))
        self.assertEqual(self.task(1)["suspended"], [5])
        (mine / "shared.txt").write_text("task\ndev\n", encoding="utf-8")  # the agent resolves it
        git(mine, "add", "shared.txt")
        git(mine, "commit", "-q", "--no-edit")
        self.hand_in(9)

        self.assertEqual(self.task(9)["status"], "done")
        self.assertNotIn("sync", [s["name"] for s in self.task(9)["sections"]])
        self.assertEqual([self.task(t)["suspended"] for t in (1, 5)], [[], []])  # the chain resumed by itself
        show = lambda ref: subprocess.run(["git", "-C", str(self.origin), "show", ref],  # noqa: E731
                                          capture_output=True, text=True).stdout
        self.assertEqual(show("chain/login:shared.txt"), "dev\n")
        self.assertEqual(show("chain/login:note.txt"), "the chain's own change\n")
        self.assertEqual(show("task/1:shared.txt"), "task\ndev\n")
        worktrees = subprocess.run(["git", "-C", str(self.repo), "worktree", "list", "--porcelain"],
                                   capture_output=True, text=True).stdout
        self.assertNotIn("refs/heads/chain/login", worktrees)  # the slot the sync reserved is free again
        self.assertIn("refs/heads/task/1", worktrees)  # the task's stays for its agent
        note = next(s["text"] for s in self.task(1)["sections"] if s["name"] == "dev merged")  # its agent is told
        self.assertIn(f"Sync #9 merged dev (origin/{self.DEV}) into your branch task/1", note)

    def test_sync_without_a_free_slot_skips_and_reports_what_it_cannot_merge(self):
        self.reconfigure("one slot, a dev branch", slots=1, dev="develop")
        if self.DEV == "main":  # else develop is there already
            git(self.clone, "push", "-q", "origin", "origin/main:refs/heads/develop")
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "login", "unit": "u", "tasks": [
            {"key": "a", "title": "A", "model_tag": "medium", "body": "x"}, {"key": "b", "title": "B", "model_tag": "medium", "body": "x"}]}),
                        encoding="utf-8")
        self.run_echo("matt-flow", "plan", str(plan))  # work 1 and 4, end 7, merge 8, post 9, land 10
        self.run_echo("tasks", "release", "8")
        mine = Path(self.step("prepare", 1)["cwd"])  # takes the one slot
        (mine / "left.txt").write_text("its agent's work, not committed\n", encoding="utf-8")
        git(self.clone, "push", "-q", "origin", "origin/main:refs/heads/task/4")  # a branch no folder holds
        self.push_to("develop", "dev.txt", "dev\n")
        self.push_to("chain/login", "chain.txt", "merged work\n")
        git(self.repo, "fetch", "-q", "origin")
        local = subprocess.run(["git", "-C", str(self.repo), "commit-tree", "origin/main^{tree}", "-p", "origin/main",
                                "-m", "local"], capture_output=True, text=True).stdout.strip()
        git(self.repo, "branch", "-f", "chain/login", local)  # diverged from origin's

        self.run_echo("tasks", "chain", "1", "sync")
        self.assertIn("chain/login has diverged from origin/chain/login", self.step("prepare", 11, fails=True))
        git(self.repo, "branch", "-f", "chain/login", "origin/chain/login")  # settled by hand
        prep = self.step("prepare", 11)
        cwd = Path(prep["cwd"])
        self.assertEqual(cwd.resolve(), (self.tmp / "project.sync" / "11").resolve())  # all slots taken: a worktree beside the project
        self.assertEqual(prep["agent_tags"], ["matt-flow"])  # the chain's branch merged clean, the rest skipped: no agent
        self.assertEqual(self.task(11)["fields"]["dev"], "origin/develop")
        self.script_turn(11)

        self.assertEqual(self.task(11)["status"], "done")
        self.assertEqual(self.task(1)["suspended"], [])
        result = next(s["text"] for s in self.task(11)["sections"] if s["name"] == "result")
        self.assertIn("Merged by the script, no agent", result)
        self.assertIn("Not synced: task/1 (task #1)", result)
        self.assertIn("task/4 (task #4): no folder holds it", result)
        for tid in (1, 4):
            note = next(s["text"] for s in self.task(tid)["sections"] if s["name"] == "dev not merged")
            self.assertIn(f"Sync #11 did not merge dev (origin/develop) into your branch task/{tid}", note)
        self.assertFalse(cwd.exists())  # its worktree is gone
        self.assertTrue((mine / "left.txt").exists())  # the dirty folder was not touched
        pushed = subprocess.run(["git", "-C", str(self.origin), "ls-tree", "--name-only", "chain/login"],
                                capture_output=True, text=True).stdout.split()
        self.assertTrue({"dev.txt", "chain.txt"} <= set(pushed), pushed)


class MattFlowSyncEdgeTests(EndToEnd):
    """The sync's edges: a sync dropped with its folder, no origin."""
    DEV = "develop"

    def test_a_dropped_sync_leaves_no_folder_behind(self):
        self.reconfigure("one slot", slots=1)
        self.plan_one()
        self.step("prepare", 1)  # takes the one slot
        self.run_echo("tasks", "chain", "1", "sync")
        first = Path(self.step("prepare", 8)["cwd"])
        self.assertEqual(first.resolve(), (self.tmp / "project.sync" / "8").resolve())
        self.run_echo("tasks", "move", "8", "dropped", "--reason", "given up")  # its folder still holds chain/login
        self.run_echo("tasks", "chain", "1", "resume")
        self.run_echo("tasks", "chain", "1", "sync")
        second = Path(self.step("prepare", 9)["cwd"])
        self.assertFalse(first.exists())  # freed before the next sync looked for the chain's folder
        self.assertEqual(second.resolve(), (self.tmp / "project.sync" / "9").resolve())
        self.assertEqual((self.task(8)["fields"]["released"], self.task(9)["fields"]["own_worktree"]), (True, True))

    def test_sync_without_origin_merges_the_local_dev_branch(self):
        git(self.repo, "remote", "remove", "origin")
        self.plan_one()
        mine = Path(self.step("prepare", 1)["cwd"])
        git(self.repo, "switch", "-q", self.DEV)
        (self.repo / "dev.txt").write_text("dev\n", encoding="utf-8")
        git(self.repo, "add", "dev.txt")
        git(self.repo, "commit", "-q", "-m", "dev")
        git(self.repo, "switch", "-q", "main")
        self.run_echo("tasks", "chain", "1", "sync")
        prep = self.step("prepare", 8)  # both merge clean: the script's
        self.assertEqual((prep["agent_tags"], self.task(8)["fields"]["dev"]), (["matt-flow"], self.DEV))
        self.script_turn(8)
        self.assertEqual((self.task(8)["status"], self.task(1)["suspended"]), ("done", []))
        files = subprocess.run(["git", "-C", str(self.repo), "ls-tree", "--name-only", "chain/login"],
                               capture_output=True, text=True).stdout.split()
        self.assertIn("dev.txt", files)


_SHARED = {}


def shared_api():
    """matt-flow's api on one project the module's unit tests share: what a fresh flow binds."""
    if "api" not in _SHARED:
        p = testkit.Project(["matt-flow"], local={"requires": {"matt-flow": ">=1"}})
        unittest.addModuleCleanup(p.close)
        _SHARED["api"] = p.api("matt-flow")
    return _SHARED["api"]


def fresh(name: str):
    """A fresh copy of the unit's module `name` as built (its globals are the test's to stub)."""
    built = module("matt-flow." + name)
    spec = importlib.util.spec_from_file_location(built.__name__, built.__file__)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def load_flow():
    """flow.py, fresh, bound to the shared project's api."""
    flow = fresh("flow")
    flow.bind(shared_api())
    return flow


class TestsInfoTests(TestCase):
    """The flow runs tests when the set has a test adapter (tests:adapters), through the tests unit it requires."""

    def flow_of(self, units):
        p = testkit.Project(units, local={"requires": {"matt-flow": ">=1"}})
        self.addCleanup(p.close)
        flow = fresh("flow")
        flow.bind(p.api("matt-flow"))
        return flow, p

    def test_no_adapter_no_tests(self):
        flow, _ = self.flow_of(["matt-flow"])
        self.assertIsNone(flow.tests_info())
        self.assertFalse(flow.has_tests())

    def test_an_adapter_runs_the_tests_unit_with_its_perma_file(self):
        flow, p = self.flow_of(["matt-flow", "tests-python"])
        self.assertTrue(flow.has_tests())
        info = flow.tests_info()
        self.assertEqual(info["unit"], "tests")
        perma = p.api("tests").store("perma").path / "red.json"
        self.assertEqual(info["perma"], perma.relative_to(p.root).as_posix())
        self.assertEqual(info["marks"], p.api("tests").store("marks").path.relative_to(p.root).as_posix())
        self.assertEqual(info["base"], "_echo/data/tests/owners/base.json")


class MarksOffTests(TestCase):
    """The chain's hand-in trusts no red mark: every mark is taken off, committed on the chain's branch."""

    def setUp(self):
        self.flow = load_flow()
        self.flow.tests_info = lambda: {**TESTS, "marks": "_echo/data/tests/marks"}
        self.repo = self.temp_root()
        git(self.repo, "init", "-q")
        for k, v in (("user.email", "test@echo"), ("user.name", "echo test")):
            git(self.repo, "config", k, v)
        (self.repo / "a.txt").write_text("a\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "start")

    def test_committed_marks_go_off_in_one_commit(self):
        marks = self.repo / "_echo/data/tests/marks"
        marks.mkdir(parents=True)
        (marks / ".format").write_text('{"format": 1}\n', encoding="utf-8")
        (marks / "red.json").write_text(json.dumps({"fake:t2": {"why": "x"}, "fake:t1": {"why": "y"}}),
                                        encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "marks")
        self.assertEqual(self.flow.marks_off(self.repo), ["fake:t1", "fake:t2"])
        self.assertFalse((marks / "red.json").exists())
        self.assertTrue((marks / ".format").exists())  # the store stays, only its marks go
        self.assertEqual(git(self.repo, "log", "-1", "--format=%s"), "chain end: the red marks off, every test must pass")
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        self.assertEqual(self.flow.marks_off(self.repo), [])  # nothing left: no commit
        self.assertEqual(git(self.repo, "rev-list", "--count", "HEAD"), "3")

    def test_uncommitted_marks_go_too_and_no_tests_no_marks(self):
        marks = self.repo / "_echo/data/tests/marks"
        marks.mkdir(parents=True)
        (marks / "red.json").write_text(json.dumps({"fake:t1": {"why": "y"}}), encoding="utf-8")
        self.assertEqual(self.flow.marks_off(self.repo), ["fake:t1"])
        self.assertFalse((marks / "red.json").exists())
        self.assertEqual(git(self.repo, "rev-list", "--count", "HEAD"), "1")
        self.flow.tests_info = lambda: None
        self.assertEqual(self.flow.marks_off(self.repo), [])


class EchoInProcessTests(TestCase):
    """echo(): a unit command of the flow's set runs in this process for the call's worktree, with the client's
    output, exit code and errors; a unit missing from the set falls back to the client."""

    tags = ("cpu-low", "disk-low")

    def setUp(self):
        self.p = self.project(units=["matt-flow"],
                              local={"requires": {"matt-flow": ">=1"}, "commands": {"probe": "probe:run"}},
                              files={"_echo/local/src/probe.py": PROBE})
        self.flow = fresh("flow")
        self.api = self.p.api("matt-flow")
        self.flow.bind(self.api)

    def normalized(self, text: str) -> str:
        """The crash output with the artifact roots normalized: the test process and the client use different roots. A
        traceback names a root as it was given, so each is replaced in that spelling and resolved (a Windows TEMP may
        be an 8.3 short path)."""
        roots = [self.p.home / "store"]
        if os.environ.get("ECHO_TEST_BUILDS"):
            roots.append(Path(os.environ["ECHO_TEST_BUILDS"]))
        for root in roots:
            for spelling in (root, root.resolve()):
                text = text.replace(str(spelling), "<store>")
        return text

    def assert_client_same(self, args, **kw):
        """The flow's echo and the project's client give the same output and exit code."""
        client = self.p.run(*args, **kw)
        got = self.flow.echo(*args, check=False, **kw)
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (client.returncode, client.stdout, client.stderr))
        return got

    def test_a_command_of_the_set_runs_in_process_with_the_client_s_answer(self):
        client = self.p.run("local", "probe", "child")
        seen, original = [], subprocess.run

        def run(cmd, *args, **kwargs):
            seen.append(cmd)
            return original(cmd, *args, **kwargs)

        with mock.patch.object(self.flow.subprocess, "run", side_effect=run):
            got = self.flow.echo("local", "probe", "child")
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (client.returncode, client.stdout, client.stderr))
        self.assertEqual(got.returncode, 0)
        self.assertIn("child out", got.stdout)
        self.assertIn("child err", got.stderr)
        self.assertFalse([c for c in seen if any(str(x).replace("\\", "/").endswith("_echo/client/echo.py")
                                                 for x in c)])

    def test_errors_and_exit_codes_surface_as_by_the_client(self):
        for args in (("local", "probe", "refuse"), ("local", "probe", "error"), ("local", "probe", "code")):
            with self.subTest(args=args):
                self.assert_client_same(args)
        with self.assertRaises(self.flow.FlowError) as e:
            self.flow.echo("local", "probe", "refuse")
        self.assertEqual(str(e.exception), "local probe: echo: local:probe refused:\nlocal:no: not allowed")
        crash_client = self.p.run("local", "probe", "crash")
        crash = self.flow.echo("local", "probe", "crash", check=False)
        self.assertEqual((crash.returncode, crash.stdout),
                         (crash_client.returncode, crash_client.stdout))
        self.assertEqual(self.normalized(crash.stderr), self.normalized(crash_client.stderr))
        self.assertIn("RuntimeError: broken", crash.stderr)
        bad = self.p.tmp / "bad-ids"
        bad.write_bytes(b"\xff\xfe\xfd")
        args = ("tests", "list", "--ids-file", str(bad))
        client = self.p.run(*args)
        got = self.flow.echo(*args, check=False)
        self.assertEqual((got.returncode, got.stdout), (client.returncode, client.stdout))
        self.assertEqual(self.normalized(got.stderr), self.normalized(client.stderr))

    def test_a_unit_missing_from_the_set_falls_back_to_the_client(self):
        client = self.p.run("nosuch", "cmd")
        client_missing = self.p.run("local", "nosuch")
        seen, original = [], subprocess.run

        def run(cmd, *args, **kwargs):
            seen.append(cmd)
            return original(cmd, *args, **kwargs)

        with mock.patch.object(self.flow.subprocess, "run", side_effect=run):
            got = self.flow.echo("nosuch", "cmd", check=False)
            missing = self.flow.echo("local", "nosuch", check=False)
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (client.returncode, client.stdout, client.stderr))
        self.assertEqual(got.returncode, 1)
        self.assertIn("no unit or core command 'nosuch'", got.stderr)
        self.assertEqual(len([c for c in seen if any(str(x).replace("\\", "/").endswith("_echo/client/echo.py")
                                                      for x in c)]), 2)
        self.assertEqual((missing.returncode, missing.stdout, missing.stderr),
                         (client_missing.returncode, client_missing.stdout, client_missing.stderr))
        self.assertIn("has no command 'nosuch'", missing.stderr)

    def test_the_scope_is_the_slot_s_root_not_the_main_checkout(self):
        slot = self.p.tmp / "slot"
        self.p.git("worktree", "add", "-q", "--detach", str(slot))
        got = self.assert_client_same(("local", "probe", "child"), cwd=slot)
        self.assertIn(f"root={slot.resolve()}", got.stdout)
        self.assertNotIn(f"root={self.p.root.resolve()}", got.stdout)
        self.assertIn(f"err root={slot.resolve()}", got.stderr)

    def test_the_call_gets_the_client_env_out_of_the_task_s_scope_and_restores_it(self):
        old = {k: os.environ.get(k) for k in ("PROBE_VALUE", "ECHO_TASK_SCOPE")}
        os.environ["PROBE_VALUE"], os.environ["ECHO_TASK_SCOPE"] = "outer", "9"
        try:
            got = self.assert_client_same(("local", "probe"), env={"PROBE_VALUE": "call"})
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertIn("env=call; scope=", got.stdout)
        self.assertEqual((os.environ.get("PROBE_VALUE"), os.environ.get("ECHO_TASK_SCOPE")),
                         (old["PROBE_VALUE"], old["ECHO_TASK_SCOPE"]))

    def test_a_slot_s_local_unit_and_settings_are_its_own_and_do_not_leak_back(self):
        slot = self.p.tmp / "slot"
        self.p.git("worktree", "add", "-q", "--detach", str(slot))
        main_first = self.flow.echo("local", "probe")
        self.assertIn("variant=main; scheme=semver", main_first.stdout)  # fills the main settings cache
        local_json = slot / "_echo/local/unit.json"
        doc = json.loads(local_json.read_text(encoding="utf-8"))
        doc["configure"] = {"versions": {"scheme": "counter"}}
        local_json.write_text(json.dumps(doc), encoding="utf-8")
        (slot / "_echo/local/src/probe.py").write_text(PROBE.replace('VARIANT = "main"', 'VARIANT = "slot"'),
                                                       encoding="utf-8")
        in_slot = self.flow.echo("local", "probe", cwd=slot)
        self.assertEqual(in_slot.returncode, 0, in_slot.stderr)
        self.assertIn(f"root={slot.resolve()}", in_slot.stdout)
        self.assertIn("variant=slot; scheme=counter", in_slot.stdout)
        main_again = self.flow.echo("local", "probe")
        self.assertIn("variant=main; scheme=semver", main_again.stdout)  # its modules and settings are back

    def test_a_same_root_call_reloads_local_its_settings_and_handlers(self):
        self.flow.echo("local", "probe")  # loads and caches the local files
        local_json = self.p.root / "_echo/local/unit.json"
        doc = json.loads(local_json.read_text(encoding="utf-8"))
        doc["configure"] = {"versions": {"scheme": "counter"}}
        local_json.write_text(json.dumps(doc), encoding="utf-8")
        (self.p.root / "_echo/local/src/probe.py").write_text(
            PROBE.replace('VARIANT = "main"', 'VARIANT = "reloaded"'), encoding="utf-8")
        got = self.flow.echo("local", "probe")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("variant=reloaded; scheme=counter", got.stdout)

    def test_scope_refuses_a_subdirectory_and_blocks_a_parent_local_package(self):
        slot = self.p.tmp / "slot"
        self.p.git("worktree", "add", "-q", "--detach", str(slot))
        sub = slot / "sub"
        sub.mkdir()
        with self.assertRaisesRegex(self.api.EchoError, "not a worktree of this clone"):
            self.api.scope(sub)
        importlib.import_module("echo_ext.local.probe")  # the parent local package is cached and imported
        pkg = sys.modules["echo_ext.local"]
        (slot / "_echo/local").rename(slot / "_elsewhere")
        scope = self.api.scope(slot)
        try:
            with self.assertRaises(ModuleNotFoundError):
                importlib.import_module("echo_ext.local")
            with self.assertRaises(ImportError):
                exec("from echo_ext import local", {})
        finally:
            scope.close()
        self.assertIs(sys.modules["echo_ext.local"], pkg)
        self.assertIs(__import__("echo_ext", fromlist=["local"]).local, pkg)

    def test_a_scope_setup_oserror_falls_back_to_the_client_before_dispatch(self):
        client_ok = self.p.run("local", "probe")
        client_err = self.p.run("local", "probe", "error")
        with mock.patch.object(self.api, "scope", side_effect=PermissionError(13, "held open")):
            ok = self.flow.echo("local", "probe", check=False)
            self.assertEqual((ok.returncode, ok.stdout, ok.stderr),
                             (client_ok.returncode, client_ok.stdout, client_ok.stderr))
            err = self.flow.echo("local", "probe", "error", check=False)
            self.assertEqual((err.returncode, err.stdout, err.stderr),
                             (client_err.returncode, client_err.stdout, client_err.stderr))
            with self.assertRaises(self.flow.FlowError) as e:
                self.flow.echo("local", "probe", "error")
            self.assertEqual(str(e.exception), "local probe: " + (client_err.stdout + client_err.stderr).strip())

    def test_scope_settings_defaults_are_not_shared_mutably(self):
        slot = self.p.tmp / "slot"
        self.p.git("worktree", "add", "-q", "--detach", str(slot))
        parent = self.api.of("tests").settings
        scope = self.api.scope(slot)
        try:
            scoped = scope.settings("tests")
            scoped["ignore"].append("marker")
            self.assertNotIn("marker", parent["ignore"])
            self.assertNotIn("marker", self.api.of("tests").settings["ignore"])
        finally:
            scope.close()
        self.assertNotIn("marker", self.api.of("tests").settings["ignore"])


class HeartbeatTests(TestCase):
    """The session heartbeat writes to its own duplicate of stdout, so an in-process command's capture leaves it
    in the runner's log."""

    tags = ("cpu-low", "disk-low")

    def test_the_heartbeat_writes_to_the_stream_it_is_given(self):
        cli = module("matt-flow.cli")

        class Once:
            waits = 0

            def wait(self, seconds):
                self.waits += 1
                return self.waits > 1

        out = io.StringIO()
        cli._beat(Once(), out)
        self.assertIn("tests running, 0 min", out.getvalue())

    def test_the_heartbeat_stream_is_a_duplicate_of_stdout(self):
        cli = module("matt-flow.cli")
        stream, own = cli._heartbeat_stream()
        if own:
            self.addCleanup(stream.close)
            self.assertNotEqual(stream.fileno(), sys.stdout.fileno())
        else:
            self.assertIs(stream, sys.stdout)


class SlotForTests(TestCase):
    """No slot for a step: slots' answer says whether to wait; its line naming each slot is the runner's wait reason."""

    def setUp(self):
        self.flow = load_flow()
        self.flow.clear_left_syncs = lambda: None
        self.flow.worktree_of = lambda branch: None

    def answer(self, err: str):
        self.flow.echo = lambda *a, **k: subprocess.CompletedProcess(list(a), 1, "", err)
        return self.flow.slot_for("t5", "task/5", "chain/x")

    def test_an_unprepared_slot_waits_with_its_reason_and_next_try(self):
        line = ("no slot is free now, the task waits: slot 1 is not prepared (hook:created: timed out after 30 s; "
                "2 attempts, the last at 2026-12-21T10:00:00+00:00), next try at 2026-12-21T10:10:00+00:00; "
                "slot 2 is taken by t4")
        self.assertEqual(self.answer(f"echo: {line}\nslot 1, the last refusal:\nhook:created: timed out\nmore\n"),
                         line)

    def test_all_taken_waits_naming_the_holders(self):
        line = "all slots are taken, the task cannot start now (1: t3, 2: t4)"
        self.assertEqual(self.answer(f"echo: {line}\n"), line)

    def sync_folder(self, wait: str):
        made = []
        self.flow.slot_for = lambda *a: wait
        self.flow.dev_branch = lambda: "develop"
        self.flow.own_worktree = lambda tid, branch: made.append((tid, branch)) or Path("own")
        self.flow.tasks = lambda *a: None
        return self.flow.sync_folder(11, "chain/x"), made

    def test_a_sync_waits_out_an_unprepared_slot_without_a_worktree_of_its_own(self):
        line = ("no slot is free now, the task waits: slot 1 is not prepared (hook:created: down; 1 attempt, the last "
                "at 2026-12-21T10:00:00+00:00), next try at 2026-12-21T10:05:00+00:00; slot 2 is taken by t4")
        self.assertEqual(self.sync_folder(line), (line, []))  # its own preparation would be refused the same way

    def test_a_sync_takes_a_worktree_of_its_own_when_every_slot_is_held(self):
        self.assertEqual(self.sync_folder("all slots are taken, the task cannot start now (1: t3, 2: t4)"),
                         (Path("own"), [(11, "chain/x")]))

    def test_no_slot_that_waiting_helps_is_an_error(self):
        with self.assertRaises(self.flow.FlowError) as e:
            self.answer("echo: no slot can take the task, none is taken (waiting will not help): slot 1 has "
                        "uncommitted changes\n")
        self.assertIn("waiting will not help", str(e.exception))


class GroupNoteTests(TestCase):
    """The note about the work's groups: numbers when there are, none (and no stale note) when there are not."""

    def setUp(self):
        self.flow = load_flow()
        self.asked, self.calls, self.sections = [], [], []
        self.answer = types.SimpleNamespace(returncode=0, stdout="", stderr="")
        self.flow.echo = lambda *a, **k: self.asked.append((a, k)) or self.answer
        self.flow.tasks = self.tasks
        self.flow.tests_info = lambda: TESTS

    def tasks(self, *a):
        self.calls.append(a)
        return {"sections": [{"name": n} for n in self.sections]} if a[0] == "show" else None

    def note(self):
        self.flow.group_note({"id": 7}, Path("slot"), "origin/chain/x")

    def test_the_numbers_of_the_work_s_own_groups_become_a_note(self):
        self.answer.stdout = "fake:g1: 3.0s wall, 1.0s in its 2 tests, 2.0s overhead\n"
        self.note()
        (args, kwargs), = self.asked
        self.assertEqual(args, ("tests", "groups", "--task", "--base", "origin/chain/x"))  # the work's own tests only
        self.assertEqual(kwargs["cwd"], Path("slot"))
        (call,) = self.calls
        self.assertEqual(call[:3], ("section", "7", "group cost"))
        self.assertIn("A note, not a failure", call[3])
        self.assertTrue(call[3].endswith("fake:g1: 3.0s wall, 1.0s in its 2 tests, 2.0s overhead"))

    def test_no_numbers_no_note_and_no_error(self):
        self.note()  # an adapter without group times: the command prints nothing
        self.answer.returncode = 1  # a tests unit without the command
        self.note()
        self.assertEqual([c for c in self.calls if c[0] == "section"], [])  # it only looked for a stale note

    def test_a_note_of_an_earlier_round_goes_when_the_numbers_do(self):
        self.sections = ["group cost", "other"]
        self.note()
        self.assertEqual(self.calls, [("show", "7"), ("section", "7", "group cost", "--remove")])


class TestsStepTests(TestCase):
    """The tests step, after the owner check: the task's own tests (`--task`: its chain's by the owner catalog), then
    FAST, the project's fast and medium tests (nothing added by file), or the agent's pick; then one answer to the
    work (the check's notes and the failures), or the PR merged when there is nothing to change."""

    def setUp(self):
        self.flow = load_flow()
        self.suites, self.backs, self.codes, self.prs, self.accepted = [], [], [], [], []
        self.work = {"id": 7, "fields": {"slot": "slot", "chain": "chain/x", "check": 9}, "sections": []}
        self.check = {"id": 9, "status": "done", "fields": {"work": 7, "rounds": 1},
                      "sections": [{"name": "opinion", "text": "OK"}]}
        self.flow.tasks = lambda *a: ({"id": 8, "fields": {"work": 7, "check": 9}, "sections": []} if a[:2] == ("show", "8")
                                      else self.check if a[:2] == ("show", "9")
                                      else self.work if a[0] == "show" else None)
        self.flow.tests_info = lambda: TESTS
        self.flow.settings = lambda: {}
        self.flow.deep = lambda: True  # test_deep_performance on: the speed rules (DeepOffTestsStepTests: off)
        self.flow.chain_base = lambda cwd, chain: f"origin/{chain}"
        self.flow.group_note = lambda *a: None
        self.reports, self.outs, self.marked = [], [], set()
        self.flow.suite = lambda cwd, *select, **kw: TestsStepTests.fake_suite(self, select, kw)
        self.flow.marked_at = lambda cwd, commit: self.marked
        self.flow.back_to_work = lambda task, work, check, changes, failed: self.backs.append((changes, failed))
        self.flow.open_pr = lambda *a, **k: self.prs.append((a, k)) and None
        self.flow.accept = lambda work: self.accepted.append(work["id"])
        self.flow.bring_chain = lambda work, cwd: self.merge_note
        self.flow.chain_moved = lambda work, cwd: self.moved
        self.flow.slot_for = lambda name, branch, base: Path("slot")
        self.flow.chain_owners = lambda work, cwd: self.owners  # the owner catalog of the chain: none by default
        self.flow.start_commit = lambda cwd, base: "5tart0000000"
        self.merge_note, self.moved, self.owners = "", False, {}

    def fake_suite(self, select: tuple, kw: dict) -> tuple[int, str]:
        """`tests run`: its code from self.codes, its output from self.outs ("out" when none is left) and, asked
        for a report, the next of self.reports written there (None or none left: the run wrote none)."""
        report = kw.pop("report", None)
        self.suites.append((select, kw))
        got = self.reports.pop(0) if report is not None and self.reports else None
        if got is not None:
            Path(report).write_text(json.dumps(got), encoding="utf-8")
        return self.codes.pop(0), (self.outs.pop(0) if self.outs else "out")

    def step(self, *codes: int) -> None:
        self.codes = list(codes)
        self.flow.run_tests(8)

    def test_own_tests_then_fast_then_the_pr_merged(self):
        self.step(0, 0)
        self.assertEqual(self.suites, [
            (("--task",), {"base": "origin/chain/x", "budget": 300.0, "never": (), "whole": True}),  # every speed
            (("--no-marked", "--not", "slow", "--not", "very-slow"),  # FAST: the rest, no marks; nothing added by the files it edited
             {"base": "origin/chain/x", "budget": 300.0, "never": (), "whole": True})])
        self.assertEqual((self.backs, len(self.prs), self.accepted), ([], 1, [7]))

    def test_own_tests_over_the_budget_go_back_to_the_agent_and_fast_waits(self):
        self.step(self.flow.OVER)
        self.assertEqual(len(self.suites), 1)
        ((changes, failed),) = self.backs
        self.assertEqual(changes, "")
        self.assertIn("The tests of your task took over 300s of budget together (wall seconds by default; with the "
                      "tests setting load_cap > 1, measured CPU load from other processes discounts it up to "
                      "load_cap) and were killed. Make them faster", failed)
        self.assertEqual((self.prs, self.accepted), ([], []))

    def test_fast_over_the_budget_is_not_the_task_s_the_agent_picks_within_180s(self):
        self.step(0, self.flow.OVER)
        ((_, failed),) = self.backs
        self.assertIn("that is not your fault", failed)
        self.assertNotIn("edited", failed)
        self.assertIn("they must run within 180s", failed)
        self.work["fields"]["tests_pick"] = ["fake:b1", "fake:b2"]
        self.suites, self.backs = [], []
        self.step(0, 0)
        self.assertEqual(self.suites[1], (("--no-marked", "--id", "fake:b1", "--id", "fake:b2"),
                                           {"budget": 180.0, "whole": True}))
        self.assertEqual(self.backs, [])

    def test_other_tests_red_go_to_an_arc_task_with_an_arc_unit(self):
        """Not the work's own tests: ARC checks them on the commit the work started from; without one: red."""
        arcs = []
        self.flow.to_arc = lambda task, work, cwd, arc: arcs.append((task["id"], arc.base, arc.ids, arc.out))
        self.reports = [{}, {"fake:b2": {"result": "failed"}, "fake:b1": {"result": "too-slow"},
                             "fake:a": {"result": "passed"}}, {"fake:b1": {"result": "too-slow"}}]
        self.flow.arc_type = lambda: "arc"
        self.step(0, 1, 1)
        self.assertEqual(self.suites[2][0], ("--id", "fake:b1"))  # too-slow: again alone first
        self.assertEqual([(t, b, i) for t, b, i, _ in arcs], [(8, "origin/chain/x", ["fake:b1", "fake:b2"])])
        self.assertEqual((self.backs, self.prs), ([], []))
        self.flow.arc_type = lambda: None
        self.reports = [{}, {"fake:b2": {"result": "failed"}}]
        self.step(0, 1)
        ((_, failed),) = self.backs
        self.assertIn("other tests of the project fail now", failed)
        self.assertEqual(len(arcs), 1)

    def test_other_tests_too_slow_that_pass_alone_are_not_bad(self):
        """One run over its limit can be the load's: each runs again alone; passed alone, nothing goes to ARC."""
        arcs = []
        self.flow.to_arc = lambda *a: arcs.append(a)
        self.reports = [{}, {"fake:b1": {"result": "too-slow"}, "fake:a": {"result": "passed"}},
                        {"fake:b1": {"result": "passed"}}]
        self.flow.arc_type = lambda: "arc"
        self.step(0, 1, 0)
        self.assertEqual([s for s, _ in self.suites[2:]], [("--id", "fake:b1")])  # `over` is no test
        self.assertEqual((arcs, self.backs, len(self.prs), self.accepted), ([], [], 1, [7]))

    def test_a_work_given_tests_runs_only_its_own(self):
        """A chain that fixes given tests (perma red): those and its new ones, no project's tests."""
        self.work["fields"]["repair_tests"] = ["fake:b1"]
        self.step(0)
        self.assertEqual(self.suites, [(("--task",), {"base": "origin/chain/x", "budget": 300.0, "never": (),
                                                      "whole": True})])
        self.assertEqual((self.backs, len(self.prs)), ([], 1))

    def test_the_check_s_changes_and_the_failures_go_back_as_one_answer(self):
        self.check["sections"] = [{"name": "opinion", "text": "CHANGES\nI'd rather name the handler login."}]
        self.step(1)
        ((changes, failed),) = self.backs
        self.assertEqual(changes, "I'd rather name the handler login.")
        self.assertIn("The tests of your task fail", failed)
        self.backs = []
        self.step(0, 0)  # green, the changes alone: back all the same, no PR
        self.assertEqual(self.backs, [("I'd rather name the handler login.", "")])
        self.assertEqual((self.prs, self.accepted), ([], []))

    def test_the_check_s_changes_go_back_at_most_three_times(self):
        self.check["sections"] = [{"name": "opinion", "text": "CHANGES\nStill not right."}]
        self.check["fields"]["changes"] = self.flow.MAX_ROUNDS
        self.step(0, 0)
        self.assertEqual((self.backs, self.accepted), ([], [7]))

    def test_conflicts_with_the_chain_go_back_in_the_answer_and_no_test_runs(self):
        self.merge_note = "chain/x moved on ... conflicts in: echo.py"
        self.step()
        self.assertEqual((self.suites, self.backs, self.prs), ([], [("", "chain/x moved on ... conflicts in: echo.py")], []))

    def test_the_chain_moved_during_the_tests_they_run_again_and_no_pr(self):
        moves = []
        tasks = self.flow.tasks
        self.flow.tasks = lambda *a: moves.append(a) if a[0] == "move" else tasks(*a)
        self.moved = True
        self.step(0, 0)
        self.assertEqual((moves, self.prs, self.accepted, self.backs), ([("move", "8", "open")], [], [], []))

    def test_a_work_s_slot_holding_another_branch_is_reserved_again_for_the_check_and_the_tests(self):
        """The slot went back (a step cut short after an old hand-in freed it) and holds another task's branch now:
        the check and the tests get a folder that holds the work's branch, and the work's field slot says it."""
        self.work["status"] = "done"
        asked, fields = [], []
        self.flow.slot_for = lambda name, branch, base: asked.append((name, branch, base)) or Path("slot2")
        tasks = self.flow.tasks
        self.flow.tasks = lambda *a: fields.append(a) if a[0] == "field" else tasks(*a)
        self.flow.check_input = lambda task, work: f"review {work['fields']['slot']}"
        got = self.flow.prepare_check({"task": {"id": 9, "fields": {"work": 7}}})
        self.assertEqual((got["cwd"], got["input"]), (str(Path("slot2")), f"review {Path('slot2')}"))
        self.assertEqual(asked, [("t7", "task/7", "chain/x")])
        self.assertEqual(fields, [("field", "7", "slot", json.dumps(str(Path("slot2"))))])
        self.assertEqual(self.flow.prepare_tests({"task": {"id": 8, "fields": {"work": 7, "check": 9}}})["cwd"],
                         str(Path("slot2")))
        self.flow.slot_for = lambda name, branch, base: "all slots are taken"
        self.assertEqual(self.flow.prepare_check({"task": {"id": 9, "fields": {"work": 7}}}),
                         {"wait": "all slots are taken"})

    def test_the_tests_wait_for_the_owner_check(self):
        self.work["status"] = "done"
        self.check["status"] = "open"
        self.assertEqual(self.flow.prepare_tests({"task": {"id": 8, "fields": {"work": 7, "check": 9}}}),
                         {"wait": "the owner check #9 is open"})


class DeepOffTestsStepTests(TestCase):
    """test_deep_performance off: the work's own tests with no budget (test_timeout bounds each), then the filler in
    the short window budget_fill on the same code; no fast+medium run of the project, no pick, no speed words."""

    def setUp(self):
        TestsStepTests.setUp(self)  # the same stand as the speed suite's
        self.flow.deep = lambda: False

    step = TestsStepTests.step

    def test_own_tests_then_the_filler_then_the_pr_merged(self):
        self.step(0, 0)
        self.assertEqual(self.suites, [
            (("--task",), {"base": "origin/chain/x", "never": (), "whole": True}),
            (("--task",), {"base": "origin/chain/x", "budget": 120.0, "never": (), "fill": True, "whole": True})])
        self.assertEqual((self.backs, len(self.prs), self.accepted), ([], 1, [7]))

    def test_the_filler_window_is_a_setting(self):
        self.flow.settings = lambda: {"budget_fill": 30}
        self.step(0, 0)
        self.assertEqual(self.suites[1][1]["budget"], 30.0)

    def test_own_tests_red_go_back_without_a_word_on_speed(self):
        self.step(1)
        self.assertEqual(len(self.suites), 1)
        ((_, failed),) = self.backs
        self.assertIn("The tests of your task fail.", failed)
        self.assertNotIn("too-slow", failed)
        self.assertNotIn("faster", failed)

    def test_a_repair_runs_only_its_own(self):
        self.work["fields"]["repair_tests"] = ["fake:a"]
        self.step(0)
        self.assertEqual(len(self.suites), 1)
        self.assertEqual(self.backs, [])


class ChainRedTests(TestCase):
    """A red test of another task of the chain (the owner catalog) is run on the commit the work started from, in the
    same round as the work's own: as the tests unit expects it there (passed), the work broke it and it goes back
    naming its owner; bad there too, or unchecked there, it is not the work's: a finding, the tests task's field
    chain_red, the work's PR check excuses it and the work goes on. The work's own red tests go back as always. Runs
    are read by their reports, every id whole."""

    OWN, SIB, SIB2 = "py:own.T.test_a", "py:sib.T.test_heavy", "py:sib.T.test_named(hello world)"

    def setUp(self):
        TestsStepTests.setUp(self)
        self.flow.deep = lambda: False
        self.flow.hang_bound = lambda: 300.0
        self.owners = {self.OWN: 7, self.SIB: 73, self.SIB2: 73}
        self.checked, self.there, self.calls = [], {self.SIB: "timeout", self.SIB2: "failed"}, []
        self.flow.at_commit = lambda cwd, commit, ids: self.checked.append((commit, ids)) or self.there
        self.flow.git = lambda *a, cwd, check=True, env=None: "he4d000000" if a == ("rev-parse", "HEAD") else ""
        self.tests_task = {"id": 8, "fields": {"work": 7, "check": 9}, "sections": []}
        shown = {8: self.tests_task, 9: self.check, 7: self.work}
        self.flow.tasks = lambda *a: self.calls.append(a) or (shown[int(a[1])] if a[0] == "show" else None)
        self.cli = []
        self.flow.tests_cli = lambda *a, **k: self.cli.append(a)  # `tests perma add` would come through here

    step = TestsStepTests.step

    def run_step(self, task_report: dict, filler_out: str = "") -> None:
        self.reports, self.outs = [task_report], ["task out", filler_out]
        self.step(1 if task_report else 0, 0)

    def red(self, *ids: str, result: str = "timeout", **more) -> dict:
        return {i: {"result": result, **more} for i in ids}

    def findings(self) -> list[str]:
        return [c[2] for c in self.calls if c[:2] == ("finding", "7")]

    def test_red_before_the_change_too_is_a_finding_the_work_goes_on_and_its_pr_excuses_it(self):
        self.run_step({**self.red(self.SIB), self.OWN: {"result": "passed"}})
        self.assertEqual(self.checked, [("5tart0000000", [self.SIB])])
        self.assertEqual(self.backs, [])
        self.assertEqual(len(self.suites), 2)  # the filler ran after it: the work went on
        self.assertEqual(self.accepted, [7])
        (finding,) = self.findings()
        self.assertIn(f"Test {self.SIB} of #73 is red on the branch of #7 (timed out at test_timeout 300s)", finding)
        self.assertIn("timed out at test_timeout 300s at 5tart00000 too, where #7 started: not #7's change", finding)
        self.assertEqual(json.loads(next(c[3] for c in self.calls if c[:3] == ("field", "8", "chain_red"))),
                         {"commit": "5tart0000000", "tests": {self.SIB: 73}})
        self.assertEqual(self.cli, [])  # never perma red: the chain owns it
        ((_, kw),) = self.prs  # the work's PR check lets it be red at this HEAD and start only
        excused = kw["excused"]
        self.assertEqual((excused["head"], excused["start"], list(excused["tests"])),
                         ("he4d000000", "5tart0000000", [self.SIB]))
        self.assertIn("a test of #73", excused["tests"][self.SIB])

    def test_passed_before_the_change_goes_back_naming_its_owner_and_the_timeout(self):
        self.there = {self.SIB: "passed"}
        self.run_step(self.red(self.SIB))
        ((_, failed),) = self.backs
        self.assertIn("Tests of other tasks of this chain fail with your change and pass without it (at 5tart00000",
                      failed)
        self.assertIn(f"- {self.SIB}: timed out at test_timeout 300s (a test of #73)", failed)
        self.assertEqual((self.findings(), self.prs), ([], []))
        self.assertEqual(len(self.suites), 1)  # no filler on a red round

    def test_skipped_or_missing_at_the_start_is_unchecked_never_a_proof(self):
        for there in ("skipped", "missing", "incomplete", "no result"):
            self.calls, self.backs, self.checked = [], [], []
            self.tests_task["fields"].pop("chain_red", None)
            self.there = {self.SIB: there}
            self.run_step(self.red(self.SIB, result="failed"))
            self.assertEqual(self.backs, [], there)
            (finding,) = self.findings()
            self.assertIn(f"it could not be checked at 5tart00000, where #7 started (its run there: {there})", finding)

    def test_a_test_marked_red_at_the_start_is_judged_as_the_tests_unit_expects_it(self):
        self.marked = {self.SIB}
        self.there = {self.SIB: "failed"}  # marked and red there: as expected there, the work broke it now
        self.run_step(self.red(self.SIB, result="passed"))
        ((_, failed),) = self.backs
        self.assertIn(f"- {self.SIB}: passed, though marked red (a test of #73)", failed)
        self.backs, self.there = [], {self.SIB: "passed"}  # marked and passed there: bad there too
        self.run_step(self.red(self.SIB, result="passed"))
        self.assertEqual(self.backs, [])
        self.assertIn("passed, though marked red at 5tart00000 too", self.findings()[-1])

    def test_own_and_sibling_red_in_one_round_are_judged_together_and_go_back_as_one_answer(self):
        self.there = {self.SIB: "passed"}
        self.run_step(self.red(self.OWN, self.SIB, result="failed"))
        ((_, failed),) = self.backs
        self.assertTrue(failed.startswith("The tests of your task fail. Tests of other tasks of this chain fail with "
                                          "your change and pass without it"))
        self.assertIn(f"- {self.OWN}: failed\n- {self.SIB}: failed (a test of #73)\n", failed)
        self.assertEqual(self.checked, [("5tart0000000", [self.SIB])])
        self.assertNotIn("leave them", failed)

    def test_a_sibling_red_before_beside_the_work_s_own_red_is_recorded_in_that_round(self):
        self.there = {self.SIB: "failed"}
        self.run_step(self.red(self.OWN, self.SIB, result="failed"))
        ((_, failed),) = self.backs
        self.assertIn(f"- {self.OWN}: failed\n", failed)
        self.assertEqual(len(self.findings()), 1)
        self.assertEqual(self.tests_task["fields"]["chain_red"], {"commit": "5tart0000000", "tests": {self.SIB: 73}})

    def test_the_answer_lists_what_is_not_the_work_s_apart_and_takes_its_lines_out_of_the_output(self):
        """The work's own failure beside a sibling's timeout red before: the agent is asked to fix its own only; the
        sibling is listed apart, owner and bound named, and its result line is not in the output it gets."""
        self.reports = [{**self.red(self.OWN, result="failed"), **self.red(self.SIB)}]
        self.outs = [f"failed: {self.OWN}\ntimeout: {self.SIB}\ntimeout: {self.SIB} (the run's budget killed it)\n"
                     "1 passed or skipped, 2 failed or not run"]
        self.step(1)
        ((_, failed),) = self.backs
        mine, apart = failed.split("Not yours, leave them")
        self.assertIn(f"- {self.OWN}: failed\n", mine)
        self.assertNotIn(self.SIB, mine)
        self.assertIn(f"- {self.SIB}: timed out at test_timeout 300s (a test of #73; timed out at test_timeout 300s "
                      "at 5tart00000 too)\n", apart)
        self.assertIn(f"failed: {self.OWN}\n", apart)  # the output stays for what goes back
        self.assertNotIn(f"timeout: {self.SIB}", apart)

    def test_a_new_test_in_no_catalog_file_is_the_work_s(self):
        self.run_step(self.red("py:new.T.test_b", result="failed"))
        ((_, failed),) = self.backs
        self.assertIn("- py:new.T.test_b: failed\n", failed)
        self.assertEqual(self.checked, [])

    def test_an_id_with_spaces_is_read_whole_and_its_owner_found(self):
        self.run_step(self.red(self.SIB2, result="failed"))
        self.assertEqual(self.checked, [("5tart0000000", [self.SIB2])])
        self.assertEqual(self.backs, [])
        self.assertIn(f"Test {self.SIB2} of #73", self.findings()[0])

    def test_judged_at_this_commit_is_not_judged_again_another_commit_is(self):
        self.tests_task["fields"]["chain_red"] = {"commit": "5tart0000000", "tests": {self.SIB: 73}}
        self.run_step(self.red(self.SIB))
        self.assertEqual((self.checked, self.backs, self.findings(), len(self.prs)), ([], [], [], 1))
        # left out of the step's runs: its hang spends no time again
        self.assertEqual([s for s, _ in self.suites], [("--task", "--skip-id", self.SIB)] * 2)
        self.tests_task["fields"]["chain_red"] = {"commit": "01d000000000", "tests": {self.SIB: 73}}
        self.suites = []
        self.run_step(self.red(self.SIB))
        self.assertEqual(self.checked, [("5tart0000000", [self.SIB])])  # the chain moved: judged again
        self.assertEqual(self.suites[0][0], ("--task",))

    def test_not_checkable_at_the_start_does_not_go_back_and_says_so(self):
        self.there = "the slot has uncommitted changes"
        self.run_step(self.red(self.SIB, result="failed"))
        self.assertEqual(self.backs, [])
        (finding,) = self.findings()
        self.assertIn("it could not be checked at 5tart00000, where #7 started (the slot has uncommitted changes)",
                      finding)
        self.assertIn("#73's to fix", finding)

    def test_a_red_run_without_a_report_is_the_work_s(self):
        self.reports, self.outs = [None], ["the adapter crashed"]
        self.step(1)
        ((_, failed),) = self.backs
        self.assertIn("The tests of your task fail.", failed)
        self.assertIn("the adapter crashed", failed)
        self.assertEqual(self.checked, [])

    def test_with_an_arc_unit_the_chain_s_tests_go_to_it_with_their_owners_and_the_work_s_own(self):
        arcs = []
        self.flow.arc_type = lambda: "arc"
        self.flow.to_arc = lambda task, work, cwd, arc: arcs.append(arc)
        self.run_step({**self.red(self.SIB), **self.red(self.OWN, result="failed")})
        (arc,) = arcs
        self.assertEqual((arc.ids, arc.owners, arc.bad, arc.mine),
                         ([self.SIB], {self.SIB: 73}, {self.SIB: "timeout", self.OWN: "failed"}, {self.OWN: "failed"}))
        self.assertEqual((self.checked, self.backs, self.prs), ([], [], []))

    def test_a_sibling_s_test_the_filler_finds_is_judged_the_same_by_its_whole_id(self):
        self.run_step({}, "filler at abc: 3 ran, 1 to fix (never red)\n  failed: " + self.SIB2 + "\n")
        self.assertEqual(self.checked, [("5tart0000000", [self.SIB2])])
        self.assertEqual((self.backs, len(self.prs)), ([], 1))

    def test_deep_on_own_red_goes_back_and_a_sibling_the_work_broke_goes_back_named(self):
        """test_deep_performance on: the same rule in the work's run (budgeted) as with it off."""
        self.flow.deep = lambda: True
        self.reports = [self.red(self.OWN, result="failed")]
        self.step(1)
        ((_, failed),) = self.backs
        self.assertTrue(failed.startswith("The tests of your task fail. "))
        self.assertIn(f"- {self.OWN}: failed\n", failed)
        self.assertEqual(self.checked, [])
        self.backs, self.there = [], {self.SIB: "passed"}
        self.reports = [self.red(self.SIB)]
        self.step(1)
        ((_, failed),) = self.backs
        self.assertIn("your change broke them", failed)
        self.assertIn(f"- {self.SIB}: timed out at test_timeout 300s (a test of #73)", failed)
        self.assertEqual((self.findings(), self.cli, self.prs), ([], [], []))

    def test_deep_the_project_s_run_skips_a_sibling_judged_not_the_work_s(self):
        self.flow.deep = lambda: True
        self.reports = [self.red(self.SIB, result="failed"), {}]
        self.step(1, 0)
        self.assertEqual(self.checked, [("5tart0000000", [self.SIB])])
        # judged in the work's run: the project's run leaves it out (a hang there would spend its budget again)
        self.assertEqual(self.suites[1][0], ("--no-marked", "--not", "slow", "--not", "very-slow", "--skip-id",
                                             self.SIB))
        self.assertEqual((self.backs, len(self.prs), self.cli), ([], 1, []))
        self.assertEqual(len(self.findings()), 1)

    def test_deep_a_sibling_s_hang_that_took_the_budget_is_isolated_and_not_the_work_s(self):
        """The work's run went over the budget with a sibling's test hung at test_timeout and another cut: the work's
        own run again alone within the budget, the cut sibling alone with no budget, then judged as one run."""
        self.flow.deep = lambda: True
        own_c = "py:own.T.test_c"
        self.owners[own_c] = 7
        self.reports = [{self.OWN: {"result": "timeout", "started": True}, self.SIB: {"result": "timeout"},
                         self.SIB2: {"result": "timeout", "started": True}, own_c: {"result": "passed", "cached": True}},
                        {self.OWN: {"result": "passed"}}, {self.SIB2: {"result": "passed"}}, {}]
        self.step(self.flow.OVER, 0, 0, 0)
        # the cached own test took no time: not run again; the one the budget cut runs afresh
        self.assertEqual([s for s, _ in self.suites[:3]],
                         [("--task",), ("--force", "--id", self.OWN), ("--id", self.SIB2)])
        self.assertEqual(self.suites[1][1]["budget"], 300.0)
        self.assertNotIn("budget", self.suites[2][1])  # bounded by test_timeout only
        self.assertEqual(self.checked, [("5tart0000000", [self.SIB])])
        self.assertEqual((self.backs, len(self.prs)), ([], 1))
        self.assertIn("timed out at test_timeout 300s at 5tart00000 too", self.findings()[0])

    def test_deep_over_the_budget_alone_too_is_the_work_s_with_the_round_s_finished_results(self):
        """Over again alone: the budget is the work's; what finished goes with it in the same round: its own hard
        timeout in words, the sibling's completed timeout judged (red before: apart, a finding), never dropped."""
        self.flow.deep = lambda: True
        own_b = "py:own.T.test_b"
        self.owners[own_b] = 7
        self.reports = [{self.OWN: {"result": "timeout", "started": True}, own_b: {"result": "timeout"},
                         self.SIB: {"result": "timeout"}},
                        {self.OWN: {"result": "timeout", "started": True}, own_b: {"result": "timeout"}}]
        self.step(self.flow.OVER, self.flow.OVER)
        ((_, failed),) = self.backs
        self.assertTrue(failed.startswith("The tests of your task took over 300s of budget together"), failed)
        self.assertIn(f"- {own_b}: timed out at test_timeout 300s\n", failed)
        self.assertEqual((self.checked, self.prs), ([("5tart0000000", [self.SIB])], []))
        self.assertIn(f"- {self.SIB}: timed out at test_timeout 300s (a test of #73;", failed.split("Not yours")[1])
        self.assertEqual(len(self.findings()), 1)
        self.backs, self.suites = [], []
        self.reports = [{self.OWN: {"result": "timeout", "started": True}, self.SIB: {"result": "passed"}}]
        self.step(self.flow.OVER)  # no sibling bad or cut: the budget is the work's, nothing runs again
        self.assertEqual(len(self.suites), 1)
        self.assertIn("took over 300s of budget together", self.backs[0][1])

    def test_deep_a_completed_own_failure_stays_whatever_its_run_again_says(self):
        """The work's own test timed out at test_timeout in the round, a sibling was cut: both pass run again alone;
        the own one goes back all the same (a completed failure of the round is no pass for a run again)."""
        self.flow.deep = lambda: True
        self.reports = [{self.OWN: {"result": "timeout"}, self.SIB2: {"result": "timeout", "started": True}},
                        {self.OWN: {"result": "passed"}}, {self.SIB2: {"result": "passed"}}]
        self.step(self.flow.OVER, 0, 0)
        ((_, failed),) = self.backs
        self.assertTrue(failed.startswith("The tests of your task fail. "), failed)
        self.assertIn(f"- {self.OWN}: timed out at test_timeout 300s\n", failed)
        self.assertEqual((self.checked, self.prs), ([], []))

    def test_deep_the_own_tests_that_spent_the_budget_run_again_afresh_and_over_it_alone_is_the_work_s(self):
        """A pass of the round is in the journal: run again without --force it would be taken from there and only the
        rest measured against a fresh budget. Every own test that ran in the round runs again, afresh."""
        self.flow.deep = lambda: True
        own_b = "py:own.T.test_b"
        self.owners[own_b] = 7
        self.reports = [{self.OWN: {"result": "passed"}, own_b: {"result": "timeout", "started": True},
                         self.SIB2: {"result": "timeout", "started": False}},
                        {self.OWN: {"result": "passed"}, own_b: {"result": "timeout", "started": True}}]
        self.step(self.flow.OVER, self.flow.OVER)
        self.assertEqual(self.suites[1][0], ("--force", "--id", self.OWN, "--id", own_b))
        ((_, failed),) = self.backs
        self.assertTrue(failed.startswith("The tests of your task took over 300s of budget together"), failed)
        self.assertEqual((self.checked, self.prs), ([], []))

    def test_a_test_two_tasks_hold_is_the_work_s_when_it_is_one_of_them(self):
        """bind gives a test to two tasks of the chain: the owner catalog lists both, by task number. The work's own
        record wins (its red never passes for another's); held by others only, the earliest one's."""
        flow = load_flow()
        rows = [{"id": "py:a.T.x", "task": 7}, {"id": "py:a.T.x", "task": 11}, {"id": "py:a.T.y", "task": 11},
                {"id": "py:a.T.y", "task": 12}, {"id": "py:a.T.z", "task": None}]
        flow.tests_cli = lambda *a, **k: subprocess.CompletedProcess(a, 0, json.dumps(rows), "")
        work = {"id": 7, "fields": {"chain": "chain/x"}}
        self.assertEqual(flow.chain_owners(work, Path("slot")), {"py:a.T.x": 7, "py:a.T.y": 11})
        self.assertEqual(flow.chain_owners({**work, "id": 12}, Path("slot")), {"py:a.T.x": 7, "py:a.T.y": 12})

    def test_deep_a_run_again_that_reports_nothing_is_the_flow_s_error_never_a_pass(self):
        self.flow.deep = lambda: True
        cut = {self.OWN: {"result": "timeout", "started": True}, self.SIB2: {"result": "timeout", "started": True}}
        for again in ([{self.OWN: {"result": "passed"}}, None], [None]):  # the cut sibling's run, the work's own
            self.reports, self.backs, self.prs = [cut, *again], [], []
            with self.assertRaisesRegex(self.flow.FlowError, "reported nothing of"):
                self.step(self.flow.OVER, 0, 1)
            self.assertEqual((self.backs, self.prs), ([], []))

    def test_deep_the_project_s_run_over_the_budget_judges_its_finished_bad_tests_first(self):
        self.flow.deep = lambda: True
        self.there = {self.SIB: "passed"}
        self.reports = [{}, {self.SIB: {"result": "failed"}, "py:other.T.x": {"result": "timeout", "started": True}}]
        self.step(0, self.flow.OVER)
        ((_, failed),) = self.backs
        self.assertIn(f"- {self.SIB}: failed (a test of #73)", failed)
        self.assertNotIn("matt-flow pick", failed)


class AtCommitTests(TestCase):
    """No ARC unit: the chain's red tests run in the work's slot at the commit it started from, each test's outcome
    from the run's report; the slot is on the work's branch again after, whatever the run did."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.repo = repo = Path(tmp.name).resolve()
        git(repo, "init", "-q", "-b", "chain/x")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
            git(repo, "config", k, v)
        (repo / "a.py").write_text("old\n", encoding="utf-8")
        git(repo, "add", "a.py")
        git(repo, "commit", "-q", "-m", "start")
        self.start = git(repo, "rev-parse", "HEAD").strip()
        git(repo, "switch", "-q", "-c", "task/7")
        (repo / "a.py").write_text("new\n", encoding="utf-8")
        git(repo, "commit", "-q", "-am", "work")
        self.flow = load_flow()
        self.flow.ignored = lambda: ()
        self.seen = []

    def suite(self, report: dict | None, rc: int = 1, out: str = ""):
        def run(cwd, *select, **kw):
            self.seen.append(((Path(cwd) / "a.py").read_text(encoding="utf-8"), select))
            if kw.get("report") and report is not None:
                Path(kw["report"]).write_text(json.dumps(report), encoding="utf-8")
            return rc, out
        self.flow.suite = run

    def head(self) -> str:
        return git(self.repo, "symbolic-ref", "--short", "HEAD").strip()

    def test_the_tests_run_at_the_start_each_by_its_report_and_the_branch_comes_back(self):
        ids = ["py:a.T.x", "py:a.T.y", "py:a.T.z(a b)", "py:a.T.s", "py:a.T.cut", "py:a.T.lost", "py:a.T.none"]
        self.suite({"py:a.T.x": {"result": "failed"}, "py:a.T.y": {"result": "passed"},
                    "py:a.T.z(a b)": {"result": "missing", "listed": False}, "py:a.T.s": {"result": "skipped"},
                    "py:a.T.cut": {"result": "timeout", "started": True}, "py:a.T.lost": {"result": "missing"}})
        got = self.flow.at_commit(self.repo, self.start, ids)
        self.assertEqual(got, {"py:a.T.x": "failed", "py:a.T.y": "passed", "py:a.T.z(a b)": "missing",
                               "py:a.T.s": "skipped", "py:a.T.cut": "incomplete", "py:a.T.lost": "incomplete",
                               "py:a.T.none": "no result"})
        (seen,) = self.seen
        # afresh: a pass the journal holds for that code (from when the owner merged) says nothing of now
        self.assertEqual(seen, ("old\n", ("--force", "--allow-missing", *[a for i in ids for a in ("--id", i)])))
        self.assertEqual((self.head(), (self.repo / "a.py").read_text(encoding="utf-8")), ("task/7", "new\n"))

    def test_a_run_without_a_report_could_not_check(self):
        self.suite(None, out="adapter: boom")
        self.assertIn("the run there wrote no report (exit 1): adapter: boom",
                      self.flow.at_commit(self.repo, self.start, ["py:a.T.x"]))
        self.assertEqual(self.head(), "task/7")

    def test_a_dirty_slot_or_a_bad_commit_is_not_checked(self):
        self.suite({})
        (self.repo / "a.py").write_text("wip\n", encoding="utf-8")
        self.assertEqual(self.flow.at_commit(self.repo, self.start, ["py:a.T.x"]), "the slot has uncommitted changes")
        git(self.repo, "checkout", "-q", "--", "a.py")
        self.assertIn("git checkout 0000000000 failed", self.flow.at_commit(self.repo, "0" * 40, ["py:a.T.x"]))
        self.assertEqual((self.seen, self.head()), ([], "task/7"))

    def test_the_branch_comes_back_when_the_run_breaks(self):
        def boom(cwd, *select, **kw):
            raise self.flow.FlowError("no adapter")
        self.flow.suite = boom
        with self.assertRaises(self.flow.FlowError):
            self.flow.at_commit(self.repo, self.start, ["py:a.T.x"])
        self.assertEqual(self.head(), "task/7")

    def test_the_marks_at_a_commit_are_read_from_git(self):
        self.flow.tests_info = lambda: {"unit": "tests", "perma": "p/red.json", "marks": "m"}
        (self.repo / "m").mkdir()
        (self.repo / "m" / "red.json").write_text(json.dumps({"py:a.T.x": {"why": "w"}}), encoding="utf-8")
        git(self.repo, "add", "m")
        git(self.repo, "commit", "-q", "-m", "mark")
        self.assertEqual((self.flow.marked_at(self.repo, "HEAD"), self.flow.marked_at(self.repo, self.start)),
                         ({"py:a.T.x"}, set()))


class TimeoutWordsTests(TestCase):
    """A timeout is named as one in every answer, at the tests unit's test_timeout."""

    def test_timeout_names_the_bound(self):
        flow = load_flow()
        flow.hang_bound = lambda: 300.0
        self.assertEqual(flow.said("timeout"), "timed out at test_timeout 300s")
        self.assertEqual(flow.said("failed"), "failed")
        flow.hang_bound = lambda: 0.0
        self.assertEqual(flow.said("timeout"), "timed out")

    def test_a_timeout_at_its_own_test_timeouts_bound_names_that_bound(self):
        flow = load_flow()
        flow.hang_bound = lambda: 300.0
        self.assertEqual(flow.said("timeout", 2.0), "timed out at its bound 2s")
        ran = flow.Ran(1, "", {"py:a": {"result": "timeout", "bound": 2}})
        bad = flow.bad_of(ran, set())
        self.assertEqual(flow.said(bad["py:a"]), "timed out at its bound 2s")
        self.assertIn("- py:a: timed out at its bound 2s\n", flow.named(bad))

    def test_filler_bad_keeps_a_hard_timeout_with_its_full_id_and_bound(self):
        flow = load_flow()
        bad = flow.filler_bad(["failed: py:case two", "timeout: py:case one (its bound 2 s)",
                               "timeout: py:plain"])
        self.assertEqual(list(bad), ["py:case two", "py:case one", "py:plain"])
        self.assertEqual(flow.said(bad["py:case two"]), "failed")
        self.assertEqual(flow.said(bad["py:case one"]), "timed out at its bound 2s")
        self.assertEqual(bad["py:plain"], "timeout")
        self.assertIsNone(getattr(bad["py:plain"], "bound", None))


class BringChainTests(TestCase):
    """The chain's branch merged into a work's branch before its tests, in a real folder."""

    def setUp(self):
        self.repo = repo = self.temp_root().resolve()
        git(repo, "init", "-q", "-b", "chain/x")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
            git(repo, "config", k, v)
        self.commit("echo.py", "def run():\n    return Project(root)\n")
        git(repo, "switch", "-q", "-c", "task/7")
        self.flow = f = load_flow()
        f.settings = lambda: {}
        self.work = {"id": 7, "fields": {"chain": "chain/x"}}

    def commit(self, name, text):
        (self.repo / name).write_text(text, encoding="utf-8")
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)

    def on_chain(self, name, text):  # a sibling task merged into the chain meanwhile
        git(self.repo, "switch", "-q", "chain/x")
        self.commit(name, text)
        git(self.repo, "switch", "-q", "task/7")

    def test_a_sibling_s_other_file_merges_and_nothing_is_said(self):
        self.commit("echo.py", "def run():\n    return _project(root)\n")
        self.on_chain("other.py", "x\n")
        self.assertTrue(self.flow.chain_moved(self.work, self.repo))
        self.assertEqual(self.flow.bring_chain(self.work, self.repo), "")
        self.assertFalse(self.flow.chain_moved(self.work, self.repo))
        self.assertEqual((self.repo / "other.py").read_text(encoding="utf-8"), "x\n")
        self.assertEqual(self.flow.bring_chain(self.work, self.repo), "")  # nothing new: no merge

    def test_the_same_lines_stay_under_way_for_the_agent(self):
        self.commit("echo.py", "def run():\n    return _project(root)\n")
        self.on_chain("echo.py", "def run():\n    _bundles_check()\n    return Project(root)\n")
        note = self.flow.bring_chain(self.work, self.repo)
        self.assertIn("chain/x moved on", note)
        self.assertIn("conflicts in: echo.py", note)
        self.assertIn("your change and the chain's both stay", note)
        self.assertEqual(self.flow.unmerged(self.repo), ["echo.py"])  # the agent resolves it in its folder
        self.assertEqual(self.flow.bring_chain(self.work, self.repo), note)  # not merged again over it


class AnswerTests(TestCase):
    """The one answer the work gets after its owner check and its tests."""

    def setUp(self):
        self.flow = load_flow()
        self.calls = []
        self.flow.tasks = lambda *a: self.calls.append(a)

    def test_the_check_s_notes_on_top_the_tests_below_and_the_order_of_the_fixes(self):
        text = self.flow.answer("Name it login.", "The tests of your task fail. out")
        self.assertTrue(text.startswith("The owner check of your work (a teammate who will own this code) asks for "
                                        "changes:\nName it login."))
        self.assertIn("\n\nThe automatic system also ran your tests:\nThe tests of your task fail. out", text)
        self.assertIn("Rework what the owner check asks first, then fix the tests against the new code", text)
        self.assertLess(text.index("Name it login."), text.index("also ran your tests"))

    def test_one_side_alone(self):
        self.assertEqual(self.flow.answer("Name it login.", ""), "The owner check of your work (a teammate who will "
                         "own this code) asks for changes:\nName it login.\n\nThe automatic system also ran your "
                         "tests: they pass.")
        text = self.flow.answer("", "red")
        self.assertEqual(text, "The automatic system ran your tests:\nred")  # no word of a check that did not run

    def test_back_to_work_sends_one_section_and_opens_the_check_then_the_tests(self):
        work = {"id": 7, "sections": [{"name": "owner notes", "text": "old"}], "fields": {}}
        check = {"id": 9, "fields": {"changes": 1}}
        task = {"id": 8, "status": "work", "fields": {"rounds": 4}}
        self.flow.back_to_work(task, work, check, "Name it login.", "red")
        self.assertEqual([c[:3] for c in self.calls], [
            ("field", "8", "rounds"), ("field", "9", "changes"), ("section", "7", "owner notes"),
            ("section", "7", "answer"), ("move", "7", "repeat"), ("move", "9", "open"), ("move", "8", "open")])
        self.assertEqual((self.calls[0][3], self.calls[1][3]), ("5", "2"))
        self.assertIn("Name it login.", self.calls[3][3])

    def test_red_tests_alone_never_run_the_check_again(self):
        task = {"id": 8, "status": "work", "fields": {"rounds": 4}}
        self.flow.back_to_work(task, {"id": 7, "sections": [], "fields": {}}, {"id": 9, "fields": {}}, "", "red")
        self.assertNotIn(("move", "9", "open"), self.calls)
        self.assertNotIn("9", [c[1] for c in self.calls if c[0] == "field"])
        self.assertEqual(self.calls[-1], ("move", "8", "open"))

    def test_the_last_round_of_notes_goes_back_without_a_review_after_it(self):
        """The third CHANGES goes back; a fourth opinion would not: the check does not run for it."""
        check = {"id": 9, "fields": {"changes": self.flow.MAX_ROUNDS - 1}}
        self.flow.back_to_work({"id": 8, "status": "work", "fields": {}}, {"id": 7, "sections": [], "fields": {}},
                               check, "Name it login.", "")
        self.assertIn(("field", "9", "changes", str(self.flow.MAX_ROUNDS)), self.calls)
        self.assertIn("Name it login.", next(c for c in self.calls if c[:3] == ("section", "7", "answer"))[3])
        self.assertNotIn(("move", "9", "open"), self.calls)
        self.assertEqual(self.calls[-1], ("move", "8", "open"))

    def test_too_many_red_rounds_block_the_tests_task(self):
        task = {"id": 8, "status": "work", "fields": {"rounds": self.flow.MAX_TEST_ROUNDS - 1}}
        self.flow.back_to_work(task, {"id": 7, "sections": [], "fields": {}}, {"id": 9, "fields": {}}, "", "red")
        self.assertEqual(self.calls[-1][:3], ("move", "8", "blocked"))
        self.assertNotIn(("move", "7", "repeat"), self.calls)

    def test_a_work_without_its_owner_check_is_refused(self):
        with self.assertRaises(self.flow.FlowError) as e:
            self.flow.check_of({"id": 8}, {"id": 7, "fields": {}})
        self.assertIn("#7 names no owner check (field check)", str(e.exception))


class ArcStepTests(TestCase):
    """matt-flow as ARC's first user: the tests task hands the other tests that failed to an ARC task in its place;
    the ARC task's callback sends the work back for those that passed before its change (with the owner check's
    notes, one answer) and marks the others perma red; a new tests task runs once the work is done again."""

    def setUp(self):
        self.flow = f = load_flow()
        self.calls, self.echoes, self.gits = [], [], []
        self.answer = types.SimpleNamespace(returncode=0, stdout="", stderr="")
        self.shown = {
            7: {"id": 7, "title": "Login", "status": "done", "labels": ["chain:x"], "sections": [],
                "fields": {"slot": "slot7", "chain": "chain/x", "tests": 8, "check": 9}},
            8: {"id": 8, "title": "Tests: Login", "labels": ["chain:x"], "sections": [],
                "fields": {"chain": "chain/x", "work": 7, "check": 9, "priority": 2, "rounds": 1}},
            9: {"id": 9, "status": "done", "sections": [{"name": "opinion", "text": "OK"}], "fields": {"work": 7}},
            31: {"id": 31, "status": "open", "sections": [], "fields": {"rounds": 1}}}
        f.tasks = self.tasks
        f.echo = lambda *a, **k: self.echoes.append((a, k)) or self.answer
        f.git = lambda *a, **k: self.gits.append(a) or "c1ea2c0mmit"
        f.slot_for = lambda name, branch, base: Path("slot7")
        f.tests_info = lambda: TESTS
        f.arc_type = lambda: "arc"
        f.arc_unit = lambda: {"type": "arc", "explicit": True}
        self.marked = set()
        f.marked_at = lambda cwd, commit: self.marked

    def tasks(self, *a):
        self.calls.append(a)
        if a[0] == "show":
            return self.shown[int(a[1])]
        if a[0] == "spawn":
            return {"id": 30 if a[1] == "8" else 31}
        return None

    def test_the_tests_task_hands_the_failures_to_an_arc_task_in_its_place(self):
        self.flow.to_arc(self.shown[8], self.shown[7], Path("slot7"),
                         self.flow.Arc(["fake:b1"], "out", "origin/chain/x", {}, {"fake:b1": "failed"}))
        self.assertIn(("merge-base", "HEAD", "origin/chain/x"), self.gits)
        spawn = next(c for c in self.calls if c[0] == "spawn")
        self.assertEqual(spawn[1:5], ("8", "ARC: other tests of #7", "--type", "arc"))
        fields = dict(spawn[i + 1].split("=", 1) for i, x in enumerate(spawn) if x == "--field")
        self.assertEqual(json.loads(fields["tests"]), ["fake:b1"])
        self.assertEqual(fields["commit"], "c1ea2c0mmit")
        self.assertEqual(json.loads(fields["callback"]), ["matt-flow", "arc-result"])
        self.assertEqual(json.loads(fields["data"]), {"work": 7, "tests_task": 8, "out": "out", "owners": {},
                                                      "bad": {"fake:b1": "failed"}, "mine": {}, "over": ""})
        self.assertEqual(fields["explicit"], "true")  # each outcome from the run's report, never passed by silence
        self.assertIn("--label", spawn)
        self.assertEqual(self.calls[-1], ("move", "8", "done"))
        self.calls = []
        self.flow.arc_unit = lambda: {"type": "arc"}  # an ARC unit that takes no explicit field: none given
        self.flow.to_arc(self.shown[8], self.shown[7], Path("slot7"),
                         self.flow.Arc(["fake:b1"], "out", "origin/chain/x", {}, {"fake:b1": "failed"}))
        self.assertNotIn("explicit=true", next(c for c in self.calls if c[0] == "spawn"))

    def result(self, owners=None, bad=None, mine=None, error=None, over=None, out="the run's tail",
               bounds=None, work_bounds=None, **results) -> str:
        data = {"work": 7, "tests_task": 8, "out": out}
        if owners is not None:
            data.update(owners=owners, bad=bad or {})
        if mine is not None:
            data["mine"] = mine
        if over is not None:
            data["over"] = over
        if work_bounds is not None:
            data["bounds"] = work_bounds
        arc = {"id": 30, "fields": {"data": data}}
        req = {"commit": "c1ea2c0mmit", "tests": list(results), "results": {} if error else results, "error": error,
               **({"bounds": bounds} if bounds is not None else {})}
        return self.flow.arc_result({"task": arc, "request": req})

    def test_passed_before_the_change_goes_back_to_the_work_failed_before_is_perma_red(self):
        said = self.result(**{"fake:b1": "passed", "fake:b2": "failed"})
        (args, kw), = self.echoes
        self.assertEqual(args[:4], ("tests", "perma", "add", "fake:b2"))
        self.assertIn("before the change of #7 (ARC #30)", args[-1])
        self.assertEqual(kw["cwd"], Path("slot7"))
        self.assertEqual(self.gits[0], ("add", "--", "_echo/tests/perma_red.json"))
        self.assertEqual(self.gits[1][:3], ("commit", "-q", "-m"))
        back = [c for c in self.calls if c[:3] == ("section", "7", "answer")]
        self.assertTrue(back[0][3].startswith("The automatic system ran your tests:"))
        self.assertIn("pass without it", back[0][3])
        self.assertIn("fake:b1", back[0][3])
        self.assertNotIn("fake:b2", back[0][3])  # perma red: never the agent's
        self.assertIn(("move", "7", "repeat"), self.calls)
        self.assertNotIn(("move", "9", "open"), self.calls)  # the check said OK: red tests alone never rerun it
        spawn = next(c for c in self.calls if c[0] == "spawn")
        self.assertEqual(spawn[1:5], ("30", "Tests: Login", "--type", "tests"))
        fields = dict(spawn[i + 1].split("=", 1) for i, x in enumerate(spawn) if x == "--field")
        self.assertEqual({k: json.loads(v) for k, v in fields.items()},
                         {"chain": "chain/x", "work": 7, "check": 9, "priority": 2, "rounds": 1})
        self.assertIn(("field", "31", "rounds", "2"), self.calls)
        self.assertIn(("field", "7", "tests", "31"), self.calls)
        self.assertIn("perma red", said)

    def test_too_slow_before_the_change_too_is_neither_the_work_s_nor_perma_red(self):
        said = self.result(**{"fake:b1": "too-slow", "fake:b2": "failed"})
        (args, _), = self.echoes
        self.assertEqual(args[:5], ("tests", "perma", "add", "fake:b2", "--why"))  # the failure only
        self.assertNotIn(("move", "7", "repeat"), self.calls)
        self.assertIn("too-slow at c1ea2c0mmi too, not #7's: fake:b1", said)

    def test_none_the_work_s_no_round_and_the_tests_run_again(self):
        self.result(**{"fake:b2": "failed"})
        self.assertNotIn(("move", "7", "repeat"), self.calls)
        spawn = next(c for c in self.calls if c[0] == "spawn")
        self.assertIn("rounds=1", spawn)

    def test_none_the_work_s_but_the_check_asks_for_changes_goes_back_with_them(self):
        self.shown[9]["sections"] = [{"name": "opinion", "text": "CHANGES\nName it login."}]
        self.result(**{"fake:b2": "failed"})
        back = [c for c in self.calls if c[:3] == ("section", "7", "answer")]
        self.assertIn("Name it login.", back[0][3])
        self.assertIn("they pass", back[0][3])
        self.assertNotIn(("field", "31", "rounds", "2"), self.calls)  # no red round

    def test_a_chain_test_red_before_is_a_finding_never_perma_red(self):
        self.flow.hang_bound = lambda: 300.0
        said = self.result(owners={"fake:s1": 73}, bad={"fake:s1": "timeout"}, **{"fake:s1": "timeout"})
        self.assertEqual(self.echoes, [])  # no `tests perma add`: the chain owns it
        self.assertNotIn(("move", "7", "repeat"), self.calls)
        (finding,) = [c for c in self.calls if c[:2] == ("finding", "7")]
        self.assertIn("Test fake:s1 of #73 is red on the branch of #7 (timed out at test_timeout 300s)", finding[2])

    def test_a_timeout_at_its_own_bound_at_the_start_commit_names_that_bound(self):
        self.flow.hang_bound = lambda: 300.0
        said = self.result(owners={"fake:s1": 73}, bad={"fake:s1": "timeout"},
                           bounds={"fake:s1": 2}, work_bounds={"fake:s1": 2}, **{"fake:s1": "timeout"})
        self.assertEqual(self.echoes, [])
        (finding,) = [c for c in self.calls if c[:2] == ("finding", "7")]
        self.assertIn("Test fake:s1 of #73 is red on the branch of #7 (timed out at its bound 2s)", finding[2])
        self.assertNotIn("test_timeout 300s", finding[2])
        spawn = next(c for c in self.calls if c[0] == "spawn")
        fields = dict(spawn[i + 1].split("=", 1) for i, x in enumerate(spawn) if x == "--field")
        self.assertEqual(json.loads(fields["chain_red"]), {"commit": "c1ea2c0mmit", "tests": {"fake:s1": 73}})
        self.assertIn("not #7's, tests of other tasks of the chain red or unchecked at c1ea2c0mmi (findings): "
                      "fake:s1 (#73)", said)

    def test_a_chain_test_arc_could_not_run_at_the_start_is_unchecked_never_the_work_s(self):
        for there in ("missing", "skipped", "incomplete", "unknown"):
            self.calls, self.echoes = [], []
            self.result(owners={"fake:s1": 73}, bad={"fake:s1": "failed"}, **{"fake:s1": there})
            self.assertEqual(self.echoes, [])
            self.assertNotIn(("move", "7", "repeat"), self.calls)
            (finding,) = [c for c in self.calls if c[:2] == ("finding", "7")]
            self.assertIn(f"it could not be checked at c1ea2c0mmi, where #7 started (its run there: {there})",
                          finding[2])

    def test_a_project_test_skipped_at_the_start_goes_back_unchecked_never_perma_red(self):
        self.result(**{"fake:b1": "skipped"})
        self.assertEqual(self.echoes, [])
        back = next(c for c in self.calls if c[:3] == ("section", "7", "answer"))[3]
        self.assertIn("could not be checked without it", back)
        self.assertIn("- fake:b1: failed (could not be checked at c1ea2c0mmi, where your task started: skipped there)",
                      back)
        self.assertNotIn("pass without it", back)

    def test_the_work_s_own_red_of_the_round_goes_back_with_what_arc_proves(self):
        self.result(owners={"fake:s1": 73}, bad={"fake:s1": "failed", "fake:own": "failed"},
                    mine={"fake:own": "failed"}, **{"fake:s1": "passed"})
        back = next(c for c in self.calls if c[:3] == ("section", "7", "answer"))[3]
        self.assertIn("The tests of your task fail. Tests of other tasks of this chain fail with your change", back)
        self.assertIn("- fake:own: failed\n- fake:s1: failed (a test of #73)\n", back)
        self.calls = []
        self.result(owners={"fake:s1": 73}, bad={"fake:s1": "failed", "fake:own": "failed"},
                    mine={"fake:own": "failed"}, out="failed: fake:own\nfailed: fake:s1\nfailed: fake:b9",
                    **{"fake:s1": "failed", "fake:b9": "failed"})  # red before: only its own go back
        back = next(c for c in self.calls if c[:3] == ("section", "7", "answer"))[3]
        mine, apart = back.split("Not yours, leave them")
        self.assertIn("- fake:own: failed\n", mine)
        self.assertNotIn("fake:s1", mine)
        self.assertIn("- fake:s1: failed (a test of #73; failed at c1ea2c0mmi too)\n", apart)
        self.assertIn("failed: fake:own", apart)  # the output: what goes back keeps its lines, the rest loses them
        self.assertNotIn("failed: fake:s1", apart)
        self.assertNotIn("fake:b9", back)  # the project's red before: perma red, out of the output too
        self.assertEqual(len([c for c in self.calls if c[:2] == ("finding", "7")]), 1)

    def test_a_comparison_that_failed_leaves_every_test_unchecked_and_the_work_s_own_go_back(self):
        """ARC's request ended with an error (the start commit wrote no report): handed over by the explicit arc
        task, it never stalls the chain: the chain's test is a finding saying why, the project's goes back
        unchecked, the work's own red tests of the round go back; nothing is perma red."""
        said = self.result(owners={"fake:s1": 73}, bad={"fake:s1": "failed", "fake:b1": "failed"},
                           mine={"fake:own": "failed"}, error="the tests run wrote no report (exit 2): listing broke",
                           **{"fake:s1": None, "fake:b1": None})
        self.assertEqual(self.echoes, [])  # never perma red
        (finding,) = [c for c in self.calls if c[:2] == ("finding", "7")]
        self.assertIn("it could not be checked at c1ea2c0mmi, where #7 started (the comparison failed: the tests "
                      "run wrote no report (exit 2): listing broke)", finding[2])
        back = next(c for c in self.calls if c[:3] == ("section", "7", "answer"))[3]
        self.assertIn("- fake:own: failed\n", back)
        self.assertIn("- fake:b1: failed (could not be checked at c1ea2c0mmi, where your task started: the "
                      "comparison failed: ", back)
        self.assertIn("the comparison at c1ea2c0mmi failed (ARC #30)", said)

    def test_the_work_s_budget_failure_of_the_round_goes_back_with_what_arc_finds(self):
        self.result(owners={"fake:s1": 73}, bad={"fake:s1": "failed"}, over="The tests of your task took over 300s. ",
                    **{"fake:s1": "failed"})
        back = next(c for c in self.calls if c[:3] == ("section", "7", "answer"))[3]
        self.assertIn("The tests of your task took over 300s. Commit, then move the task to done again:\n", back)
        self.assertIn("- fake:s1: failed (a test of #73; failed at c1ea2c0mmi too)", back)

    def test_a_marked_red_test_red_at_the_start_is_as_expected_there(self):
        self.marked = {"fake:b1"}
        self.result(**{"fake:b1": "failed"})  # marked red there and red: the work's change made it pass or skip
        self.assertEqual(self.echoes, [])
        back = next(c for c in self.calls if c[:3] == ("section", "7", "answer"))[3]
        self.assertIn("pass without it", back)

    def test_a_chain_test_the_work_broke_goes_back_naming_its_owner(self):
        self.flow.hang_bound = lambda: 300.0
        self.result(owners={"fake:s1": 73}, bad={"fake:s1": "timeout", "fake:b2": "failed"},
                    **{"fake:s1": "passed", "fake:b2": "failed"})
        (args, _), = self.echoes
        self.assertEqual(args[:4], ("tests", "perma", "add", "fake:b2"))  # the project's red before: perma red
        back = next(c for c in self.calls if c[:3] == ("section", "7", "answer"))[3]
        self.assertIn("Tests of other tasks of this chain fail with your change and pass without it", back)
        self.assertIn("- fake:s1: timed out at test_timeout 300s (a test of #73)", back)
        self.assertEqual([c for c in self.calls if c[0] == "finding"], [])

    def test_a_tests_task_waits_while_its_work_is_back_with_the_agent(self):
        self.shown[7]["status"] = "repeat"
        self.assertEqual(self.flow.prepare_tests({"task": self.shown[8]}), {"wait": "the work #7 is repeat"})
        self.shown[7]["status"] = "done"
        self.assertEqual(self.flow.prepare_tests({"task": self.shown[8]})["input"], "tests")


class MattFlowLocalChainTests(TestCase):
    """No origin: the chain's branch is made from the dev branch, not from what the main checkout has checked out."""

    def test_chain_branch_starts_from_the_dev_branch(self):
        p = self.project(units=["matt-flow"], local={"requires": {"matt-flow": ">=1"}, "configure": {
            "pr": {"dev": "develop", "staging": "no-such-staging"}}})
        repo = p.root
        git(repo, "switch", "-q", "-c", "develop")
        (repo / "dev-only.txt").write_text("x\n", encoding="utf-8")
        git(repo, "add", "dev-only.txt")
        git(repo, "commit", "-q", "-m", "dev")
        git(repo, "switch", "-q", "-c", "elsewhere", "main")  # checked out: neither main nor develop
        flow = fresh("flow")
        flow.bind(p.api("matt-flow"))
        flow.ensure_chain("chain/x")
        self.assertEqual(git(repo, "rev-parse", "chain/x"), git(repo, "rev-parse", "develop"))


class MattFlowConflictedMergeTests(EndToEnd):
    """The chain into dev with conflicts: merge-dev hands the merge to a task it spawns; its slot is free after."""

    tags = ("cpu-low", "disk-low")

    def test_a_conflicted_merge_is_resolved_by_the_spawned_task_and_the_merge_slot_is_freed(self):
        # Both accounts support the merge model. Only one may resolve this conflict.
        settings = self.p.home / "settings.json"
        config = json.loads(settings.read_text(encoding="utf-8"))
        instances = config["agents"]["instances"]
        account = self.p.home / "private"
        account.mkdir()
        instances["allowed"] = dict(instances["stand"], home=str(account), tags=["private"], priority=200)
        settings.write_text(json.dumps(config), encoding="utf-8")
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "t", "unit": "u", "tasks": [{"key": "a", "title": "Merged", "model_tag": "medium",
                                                                    "body": "x"}]}), encoding="utf-8")
        made = json.loads(self.run_echo("matt-flow", "plan", str(plan)))
        self.assertEqual((made["merge"], made["post_merge"], made["land"]), (5, 6, 7))
        self.run_echo("tasks", "field", "5", "agent_tags", '["private"]')
        self.run_echo("tasks", "release", "7")
        r = self.client("runner", "start", "--once", env={"FAKE_DEV_CONFLICT": "1"}, timeout=RUN_SECONDS)
        log = r.stdout + r.stderr
        self.assertEqual({t: self.task(t)["status"] for t in range(1, 9)}, dict.fromkeys(range(1, 9), "done"), log)
        calls = [c for c in map(json.loads, self.agent_log.read_text(encoding="utf-8").splitlines())
                 if c["type"] == "merge-dev"]
        self.assertEqual([c["task"] for c in calls], [8])  # spawned by merge-dev 5
        self.assertEqual(self.task(8)["fields"]["spawned_by"], 5)
        self.assertEqual(self.task(8)["fields"]["agent_tags"], ["private"])
        store, runs = self.runs()
        with store:
            self.assertEqual(runs.last_run(5)["backend"], "matt-flow")
            self.assertEqual(runs.last_run(8)["backend"], "allowed")
        self.assertEqual(self.task(5)["fields"]["resolved_by"], 8)
        self.assertIn("Left to you:\n- chain/", calls[0]["prompt"])  # the merge plan
        self.assertIn("): task1.txt", calls[0]["prompt"])
        self.assertIn("with conflicts in:\n- task1.txt", calls[0]["prompt"])
        self.assertEqual(self.task(5)["fields"]["conflicts"], True)
        merged = subprocess.run(["git", "-C", str(self.origin), "show", "main:task1.txt"], capture_output=True,
                                text=True).stdout
        self.assertEqual(merged.splitlines(), ["work", "dev's line"])  # neither side lost
        dev = git(self.origin, "rev-parse", "main")
        self.assertEqual((self.tmp / "merged.log").read_text(encoding="utf-8").splitlines(), [f"chain/t {dev}"])
        held = subprocess.run(["git", "-C", str(self.repo), "worktree", "list", "--porcelain"], capture_output=True,
                              text=True).stdout
        self.assertNotIn("refs/heads/chain/t", held)  # the merge slot is free after the handed-off merge (#143)


class ChainEndTests(TestCase):
    """chain-end's finish, on the real `tests run` command lines: the chain's fast and medium tests within budget_end;
    too-slow only: run again alone; over it or red goes back to the agent; green: the filler, whose findings become
    draft tasks, then the PR."""

    SLOW = ("too-slow: py:a.T.test_z (6.2s > 5s x1 = 5.0s)\n"
            "too-slow: over the limit of the speed after the test's measured one. ...\n"
            "3 passed or skipped, 1 failed or not run\n")
    FILLER = ("filler: 4 test(s) by the lowest actuality on main, shuffled\n"
              "filler at abc123: 4 ran, 3 to fix (never red)\n"
              "  failed: py:a.T.test_x\n"
              "  order-dependent: py:a.T.test_y (failed in the shuffled order, passed alone)\n"
              "  too-slow: py:a.T.test_z (2.0s > 1.5s)\n")

    def setUp(self):
        self.flow = load_flow()
        self.calls, self.runs, self.prs, self.listed, self.answers = [], [], [], [], []
        self.task = {"id": 9, "status": "done", "fields": {"slot": "slot", "chain": "chain/login"}, "sections": []}
        self.other = {"id": 50, "sections": [{"name": "seen again", "text": "chain/old (task #3) at commit 0ld: x"}]}
        f = self.flow
        f.tasks = self.tasks
        f.settings = lambda: {}
        f.deep = lambda: True  # test_deep_performance on: the speed budgets
        f.uncommitted = lambda task, cwd: True
        f.tests_info = lambda: TESTS
        f.echo = self.echo
        f.git = lambda *a, **k: "abc123"
        f.has_origin = lambda cwd: False
        f.dev_branch = lambda: "develop"
        f.open_pr = lambda task, cwd, keep_slot, never=("very-slow",): self.prs.append(never)

    def echo(self, *a, **k):
        self.runs.append((a, k))
        code, out = self.answers.pop(0) if self.answers else (0, "")
        return types.SimpleNamespace(returncode=code, stdout=out, stderr="")

    def tasks(self, *a):
        self.calls.append(a)
        if a[0] == "show":
            return self.task if a[1] == "9" else self.other
        if a[0] == "list":
            return self.listed
        if a[0] == "add":
            return {"id": 100 + len([c for c in self.calls if c[0] == "add"])}
        return None

    def finish(self):
        self.flow.finish_end({"task": {"id": 9}})

    def moves(self) -> list:
        """Every move of this task by its first three items: a send-back is one repeat, never a block."""
        return [c[:3] for c in self.calls if c[:1] == ("move",) and c[1] == "9"]

    def sent_back(self) -> str:
        (section,) = [c for c in self.calls if c[:3] == ("section", "9", "tests")]
        self.assertEqual(self.moves(), [("move", "9", "repeat")])
        return section[3]

    def test_the_chain_s_fast_and_medium_tests_run_within_the_budget(self):
        self.finish()
        (args, kwargs), (fill, fill_kwargs) = self.runs
        self.assertEqual(args, ("tests", "run", "--task", "--base", "develop", "--budget", "600"))
        # no settings: 10 minutes; neither slow nor very-slow at hand-in; --task against the dev branch, named;
        # the filler the same
        self.assertEqual(kwargs["env"], {"ECHO_TESTS_NOT": "slow,very-slow"})
        self.assertEqual((fill[:3], fill[-1], fill_kwargs["env"]), (args[:3], "--fill", kwargs["env"]))
        self.assertLessEqual(float(fill[fill.index("--budget") + 1]), 600)
        self.assertEqual(self.prs, [("slow", "very-slow")])  # the PR's check skips what never ran here

    def test_over_the_budget_goes_back_to_make_them_faster(self):
        self.flow.settings = lambda: {"budget_end": 120}
        self.answers = [(self.flow.OVER, "over budget: the run spent its 120s of budget and was killed")]
        self.finish()
        text = self.sent_back()
        self.assertIn("took over 120s of budget together (wall seconds by default; with the tests setting load_cap "
                      "> 1, measured CPU load from other processes discounts it up to load_cap) and were killed", text)
        self.assertIn("faster", text)
        self.assertEqual((len(self.runs), self.prs), (1, []))  # no filler, no PR
        self.assertEqual([c for c in self.calls if c[0] == "field"], [])  # no round to count

    def test_over_the_budget_a_fourth_and_a_fifth_time_are_still_sent_back(self):
        for rounds in (2, 3, 4):  # over the budget the 3rd time (the old cutoff), 4th, 5th
            self.calls.clear()
            self.task["fields"]["over_rounds"] = rounds  # what an older flow counted
            self.answers = [(self.flow.OVER, "over budget")]
            self.finish()
            text = self.sent_back()  # one repeat, never blocked
            self.assertIn("took over 600s of budget together (wall seconds by default; with the tests setting "
                          "load_cap > 1, measured CPU load from other processes discounts it up to load_cap) and were "
                          "killed", text)
            self.assertNotIn("round ", text)  # no round counter in what the agent reads
            self.assertEqual([c for c in self.calls if c[0] == "field"], [])  # no round counted either

    def test_red_goes_back_as_before_without_filler(self):
        self.answers = [(1, "failed: py:a.T.test_x\n3 passed or skipped, 1 failed or not run\n")]
        self.finish()
        self.assertIn("The chain's tests fail", self.sent_back())
        self.assertEqual((len(self.runs), self.prs), (1, []))
        self.assertIn(("field", "9", "test_rounds", "1"), self.calls)

    def test_too_slow_in_the_parallel_run_passed_alone_is_green(self):
        self.answers = [(1, self.SLOW), (0, "1 passed or skipped, 0 failed or not run\n")]
        self.finish()
        (alone, kwargs) = self.runs[1]
        self.assertEqual(alone[:4], ("tests", "run", "--id", "py:a.T.test_z"))
        self.assertEqual(kwargs["env"]["ECHO_TESTS_NOT"], "slow,very-slow")
        self.assertEqual(self.runs[2][0][-1], "--fill")  # green: the filler, then the PR
        self.assertEqual((len(self.prs), [c for c in self.calls if c[0] == "move"]), (1, []))

    def test_too_slow_again_alone_goes_back(self):
        self.answers = [(1, self.SLOW), (1, "too-slow: py:a.T.test_z (6.0s > 5s x1 = 5.0s)\n")]
        self.finish()
        text = self.sent_back()
        self.assertIn("run again alone, py:a.T.test_z", text)
        self.assertIn("this can be load", text)
        self.assertEqual((len(self.runs), self.prs), (2, []))
        self.assertEqual([c for c in self.calls if c[0] == "field"], [])  # no round to count

    def test_too_slow_alone_a_fourth_time_is_still_sent_back(self):
        for rounds in (2, 3):  # too-slow only the 3rd time (the old cutoff) and the 4th
            self.calls.clear()
            self.task["fields"]["slow_rounds"] = rounds  # what an older flow counted
            self.answers = [(1, self.SLOW), (1, "too-slow: py:a.T.test_z (6.0s > 5s x1 = 5.0s)\n")]
            self.finish()
            text = self.sent_back()  # one repeat, never blocked
            self.assertIn("run again alone, py:a.T.test_z", text)
            self.assertNotIn("round ", text)  # no round counter in what the agent reads
            self.assertNotIn("tests run again", text)  # no promise of what the system does next
            self.assertNotIn("runs it again", text)
            self.assertEqual([c for c in self.calls if c[0] == "field"], [])  # no round counted either

    def test_red_a_99th_time_still_blocks(self):  # MAX_TEST_ROUNDS is not touched
        self.task["fields"]["test_rounds"] = 98
        self.answers = [(1, "failed: py:a.T.test_x\n3 passed or skipped, 1 failed or not run\n")]
        self.finish()
        (move,) = [c for c in self.calls if c[0] == "move"]
        self.assertEqual(move[:3], ("move", "9", "blocked"))
        self.assertIn("the tests failed 99 times", move[4])
        self.assertIn(("field", "9", "test_rounds", "99"), self.calls)

    def test_no_time_left_to_run_it_alone_keeps_the_red_never_over(self):
        self.flow.settings = lambda: {"budget_end": 10}  # below RERUN_FLOOR from the start
        self.answers = [(1, self.SLOW)]
        self.finish()
        self.assertIn("py:a.T.test_z: too-slow, no time left in the budget to run it again alone", self.sent_back())
        self.assertEqual(len(self.runs), 1)  # nothing run again
        self.assertEqual([c for c in self.calls if c[0] == "field"], [])

    def test_a_run_alone_cut_by_the_budget_is_not_over_budget(self):
        self.answers = [(1, self.SLOW),
                        (self.flow.OVER, "over budget: the run spent its 590s of budget and was killed")]
        self.finish()
        text = self.sent_back()
        self.assertIn("py:a.T.test_z: its run alone was cut at the end of the budget", text)
        self.assertNotIn("took over", text)  # the chain's run itself finished inside the budget
        self.assertEqual([c for c in self.calls if c[0] == "field"], [])

    def test_one_budget_of_clean_seconds_over_the_run_and_its_rerun_alone(self):
        """The run's verdict says what it spent of the budget in clean seconds: the rerun alone gets the rest, not
        what the wall clock left (the machine's load took the difference)."""
        spent = "budget: 100.0s clean of 600s spent in 450.0s wall; load by others: cpu 70% (peak 90%)\n"
        self.answers = [(1, self.SLOW + spent), (0, "1 passed or skipped, 0 failed or not run\n")]
        self.finish()
        (first, _), (again, _), (fill, _) = self.runs
        self.assertEqual(first[3:7], ("--base", "develop", "--budget", "600"))
        self.assertEqual(again[2:], ("--id", "py:a.T.test_z", "--base", "develop", "--budget", "500"))
        self.assertLessEqual(float(fill[fill.index("--budget") + 1]), 500)
        self.assertGreater(float(fill[fill.index("--budget") + 1]), 499)  # this test's wall time is no clean time

    def test_a_run_without_a_verdict_spends_its_wall_time(self):
        self.assertEqual(self.flow.spent("3 passed or skipped, 0 failed or not run", 7.5), 7.5)
        self.assertEqual(self.flow.spent("budget: 2.5s clean of 9s spent in 7.5s wall; load by others: ...", 7.5),
                         2.5)

    def test_a_call_s_time_outside_the_run_s_window_costs_wall_seconds(self):
        """echo's start, listing and selecting the tests and the report after are outside the verdict's window: they
        cost wall seconds, so an idle machine ends a budget over several runs at the budget, as before."""
        verdict = "budget: 10.0s clean of 100s spent in 20.0s wall; load by others: cpu 60% (peak 80%), x2.50\n"
        self.flow.suite = lambda *a, **k: (0, verdict)
        self.flow.time = types.SimpleNamespace(monotonic=iter([0.0, 30.0]).__next__)  # the call took 30s
        clock = self.flow.Clean(100)
        clock.run(Path("."), "--task")
        self.assertEqual(clock.left(), 80.0)  # 10s clean in the window, 10s at wall speed outside it
        grown = "budget: 12.0s clean of 10s + 2.0s for the filler spent in 14.0s wall; load by others: ..."
        self.assertEqual(self.flow.spent(grown, 15.0), 13.0)

    def test_a_failure_beside_a_too_slow_runs_nothing_again(self):
        self.answers = [(1, "failed: py:a.T.test_x\n" + self.SLOW.replace("1 failed", "2 failed"))]
        self.finish()
        self.assertIn("The chain's tests fail", self.sent_back())
        self.assertEqual(len(self.runs), 1)

    def test_green_fills_the_time_left_and_makes_draft_tasks(self):
        self.answers = [(0, ""), (0, self.FILLER)]
        self.listed = [{"id": 50, "title": "make test py:a.T.test_z faster", "status": "draft"},
                       {"id": 51, "title": "fix test py:a.T.test_x: it fails", "status": "closed"}]  # gone
        self.finish()
        adds = [c for c in self.calls if c[0] == "add"]
        self.assertEqual([a[1] for a in adds], ["fix test py:a.T.test_x: it fails",
                                                "fix test py:a.T.test_y: it leaks state"])  # test_z's is there
        for a in adds:
            self.assertEqual(a[a.index("--model-tag") + 1], "medium")
            self.assertEqual([a[i + 1] for i, w in enumerate(a) if w == "--label"], ["chain:login", "tests"])
            self.assertIn("at commit abc123", a[a.index("--body") + 1])
            self.assertNotIn("--dep", a)  # nothing waits for it
        (again,) = [c for c in self.calls if c[:3] == ("section", "50", "seen again")]
        self.assertEqual(again[3].splitlines(), ["chain/old (task #3) at commit 0ld: x",
                                                 "chain/login (task #9) at commit abc123: too-slow: py:a.T.test_z "
                                                 "(2.0s > 1.5s)"])
        (section,) = [c for c in self.calls if c[:3] == ("section", "9", "filler")]
        self.assertEqual(section[3].splitlines(), [
            "filler at abc123: 3 to fix", "failed: py:a.T.test_x: draft task #101",
            "order-dependent: py:a.T.test_y (failed in the shuffled order, passed alone): draft task #102",
            "too-slow: py:a.T.test_z (2.0s > 1.5s): task #50 is already there (this commit added to it)"])
        self.assertIn(("field", "9", "filled", '"abc123"'), self.calls)
        self.assertEqual(len(self.prs), 1)  # never blocking: the PR follows

    def test_the_filler_runs_once_per_commit(self):
        self.task["fields"]["filled"] = "abc123"  # a refused PR brought the task here again
        self.finish()
        self.assertEqual((len(self.runs), len(self.prs)), (1, 1))

    def test_a_filler_that_did_not_run_says_so_and_the_hand_in_goes_on(self):
        self.answers = [(0, ""), (2, "usage: tests run ... unrecognized arguments: --fill")]  # a tests unit without the filler
        self.finish()
        (section,) = [c for c in self.calls if c[:3] == ("section", "9", "filler")]
        self.assertIn("The filler did not run (exit code 2); the hand-in went on", section[3])
        self.assertIn("unrecognized arguments: --fill", section[3])
        self.assertEqual([c for c in self.calls if c[0] in ("add", "field")], [])  # not marked filled: tried again
        self.assertEqual(len(self.prs), 1)


class MergeDevGitTests(TestCase):
    """merge-dev in a real folder: the dev branch is merged into the chain's branch (conflicts left to the agent),
    and the agent's merge is checked before anything is pushed."""

    def setUp(self):
        self.repo = repo = self.temp_root().resolve()
        git(repo, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
            git(repo, "config", k, v)
        self.write("a.txt", "one\ntwo\nthree\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "base")
        git(repo, "switch", "-q", "-c", "chain/x")
        self.write("chain.txt", "chain\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "chain")
        self.flow = f = load_flow()
        self.calls = []
        self.task = {"id": 8, "fields": {"chain": "chain/x"}, "sections": []}
        f.tasks = lambda *a: self.calls.append(a)
        f.dev_branch = lambda: "main"
        self.hits = f.ignored()[0] + "dev.jsonl"  # catalog's hits: their lines always unioned

    def write(self, name, text):
        (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / name).write_text(text, encoding="utf-8")

    def on_dev(self, name, text):
        git(self.repo, "switch", "-q", "main")
        self.write(name, text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "dev")
        git(self.repo, "switch", "-q", "chain/x")

    def rev(self, ref):
        return subprocess.run(["git", "-C", str(self.repo), "rev-parse", ref], capture_output=True,
                              text=True).stdout.strip()

    def sent_back(self) -> str:
        (section,) = [c for c in self.calls if c[:3] == ("section", "8", "merge")]
        self.assertIn(("move", "8", "repeat"), self.calls)
        return section[3]

    def test_dev_comes_in_with_a_merge_commit_and_its_commits_are_kept(self):
        before = self.rev("HEAD")
        self.on_dev("dev.txt", "dev\n")
        self.assertEqual(self.flow.bring_dev(self.task, self.repo), [])
        self.assertEqual(self.rev("HEAD^1"), before)  # the chain's history stays as it was: no rebase
        self.assertEqual(self.rev("HEAD^2"), self.rev("main"))
        self.assertEqual((self.task["fields"]["before"], self.task["fields"]["dev_at"]), (before, self.rev("main")))
        self.assertNotIn("conflicts", self.task["fields"])

    def test_nothing_new_on_dev_merges_nothing(self):
        before = self.rev("HEAD")
        self.assertEqual(self.flow.bring_dev(self.task, self.repo), [])
        self.assertEqual(self.rev("HEAD"), before)

    def test_conflicts_are_left_to_the_agent_and_never_merged_twice(self):
        self.write("a.txt", "one\nchain's two\nthree\n")
        git(self.repo, "commit", "-q", "-am", "chain's two")
        self.on_dev("a.txt", "one\ndev's two\nthree\n")
        self.assertEqual(self.flow.bring_dev(self.task, self.repo), ["a.txt"])
        self.assertTrue(self.flow.merging(self.repo))
        self.assertEqual((self.task["fields"]["conflicts"], self.task["fields"]["conflict_files"]), (True, ["a.txt"]))
        self.assertIn(("field", "8", "conflicts", "true"), self.calls)
        self.assertEqual(self.flow.bring_dev(self.task, self.repo), ["a.txt"])  # the agent's merge, under way

    def conflict(self):
        self.write("a.txt", "one\nchain's two\nthree\n")
        git(self.repo, "commit", "-q", "-am", "chain's two")
        self.on_dev("a.txt", "one\ndev's two\nthree\n")
        self.flow.bring_dev(self.task, self.repo)

    def by_script(self, merge=None):
        f = self.flow
        f.tasks = lambda *a: (self.calls.append(a), {"id": 20} if a[0] == "spawn" else
                              self.task if a[0] == "show" else None)[1]
        f.settings = lambda: {"merge": merge or {}}
        self.task.setdefault("labels", ["chain:x"])
        self.task.setdefault("title", "Merge")
        self.task.setdefault("type", "merge-dev")
        files = f.bring_dev(self.task, self.repo)
        if not f.scripted(self.task):
            return None
        return f.by_script(self.task, self.repo, lambda cfg: f.merge_dev_merges(self.task, self.repo, files, cfg))

    def both(self, name, chain, dev):
        self.write(name, chain)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "chain's")
        self.on_dev(name, dev)

    def base(self, name, text):
        git(self.repo, "switch", "-q", "main")
        self.write(name, text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base " + name)
        git(self.repo, "switch", "-q", "chain/x")
        git(self.repo, "merge", "-q", "--no-edit", "main")

    def test_the_script_unions_append_only_files_and_bumps_versions_with_no_agent(self):
        self.base(self.hits, "{\"a\": 0}\n")
        self.base("b/bundle.json", "{\n \"name\": \"b\",\n \"version\": \"3\"\n}\n")
        self.write("b/bundle.json", "{\n \"name\": \"b\",\n \"version\": \"4\"\n}\n")
        self.both(self.hits, "{\"a\": 0}\n{\"chain\": 1}\n", "{\"a\": 0}\n{\"dev\": 1}\n")
        git(self.repo, "switch", "-q", "main")
        self.write("b/bundle.json", "{\n \"name\": \"b\",\n \"version\": \"5\"\n}\n")
        git(self.repo, "commit", "-q", "-am", "dev bumps")
        git(self.repo, "switch", "-q", "chain/x")
        session = self.by_script({"version": ["*.json"]})
        self.assertEqual(session["agent_tags"], ["matt-flow"])
        self.assertFalse(self.flow.merging(self.repo))  # committed
        self.assertEqual((self.repo / self.hits).read_text(encoding="utf-8"),
                         "{\"a\": 0}\n{\"chain\": 1}\n{\"dev\": 1}\n")
        self.assertIn("\"version\": \"6\"", (self.repo / "b/bundle.json").read_text(encoding="utf-8"))
        self.assertEqual(self.task["fields"]["changed_on_purpose"], ["b/bundle.json"])
        self.assertIn(f"{self.hits}: both sides' lines", self.task["fields"]["mechanical"])
        self.assertEqual(self.task["fields"]["merge_head"], self.rev("HEAD"))
        self.assertFalse([c for c in self.calls if c[0] == "spawn"])

    def test_a_clean_merge_needs_no_agent(self):
        self.on_dev("dev.txt", "dev\n")
        self.assertEqual(self.by_script()["agent_tags"], ["matt-flow"])
        self.assertEqual(self.task["fields"]["mechanical"], "no conflicts")

    def test_a_conflicting_base_json_unions_both_sides_never_one_side(self):
        base = "_echo/data/tests/owners/base.json"
        self.base(base, "{\n \"tests\": [\n  \"t:base\"\n ]\n}\n")
        self.write(base, "{\n \"tests\": [\n  \"t:base\",\n  \"t:chain\"\n ]\n}\n")
        git(self.repo, "commit", "-q", "-am", "chain's base")
        self.on_dev(base, "{\n \"tests\": [\n  \"t:base\",\n  \"t:dev\"\n ]\n}\n")
        self.flow.tests_info = lambda: {"base": base}
        self.flow.tests_cli = lambda *a, **k: self.fail("no discovery in a merge")  # no test is claimed as base here
        session = self.by_script()
        self.assertEqual(session["agent_tags"], ["matt-flow"])  # the script settled it: no agent
        self.assertFalse([c for c in self.calls if c[0] == "spawn"])
        self.assertFalse(self.flow.merging(self.repo))
        self.assertEqual(json.loads((self.repo / base).read_text(encoding="utf-8"))["tests"],
                         ["t:base", "t:chain", "t:dev"])  # both sides kept
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_a_bom_prefixed_base_record_is_read_and_unioned_without_loss(self):
        base = "_echo/data/tests/owners/base.json"
        self.base(base, json.dumps({"tests": ["t:base"]}, indent=1) + "\n")
        self.write(base, "\ufeff" + json.dumps({"tests": ["t:base", "t:chain"]}, indent=1) + "\n")
        git(self.repo, "commit", "-q", "-am", "chain's base")
        self.on_dev(base, json.dumps({"tests": ["t:base", "t:dev"]}, indent=1) + "\n")
        self.flow.tests_info = lambda: {"base": base}
        self.flow.tests_cli = lambda *a, **k: self.fail("no discovery in a merge")
        self.by_script()
        self.assertEqual(json.loads((self.repo / base).read_text(encoding="utf-8"))["tests"],
                         ["t:base", "t:chain", "t:dev"])

    def test_refresh_keeps_the_tests_owners_base_took_out_of_the_required_run(self):
        base = "_echo/data/tests/owners/base.json"
        path = self.repo / base
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"tests": ["t:base"]}, indent=1) + "\n", encoding="utf-8")
        git(self.repo, "add", base)
        git(self.repo, "commit", "-q", "-m", "base catalog")
        self.flow.tests_info = lambda: {"base": base}
        asked = []
        def cli(*a, **k):
            if a[:2] == ("list", "--task"):
                ids = ["t:task", "t:new"] if not asked else ["t:task"]
                return types.SimpleNamespace(returncode=0, stdout=json.dumps([{"id": i} for i in ids]), stderr="")
            if a[:2] == ("owners", "base"):
                asked.append(True)
                path.write_text(json.dumps({"tests": ["t:base", "t:new"]}, indent=1) + "\n", encoding="utf-8")
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            self.fail(a)
        self.flow.tests_cli = cli
        head = self.rev("HEAD")
        task = {"id": 8, "fields": {"chain": "chain/x", "merge_head": head}, "sections": []}
        self.flow.refresh_owners_base(task, self.repo)
        self.assertEqual(task["fields"]["owners_required"], ["t:new"])  # the run still includes it
        self.assertEqual(task["fields"]["merge_head"], self.rev("HEAD"))  # moved over the script's commit only
        self.assertNotEqual(self.rev("HEAD"), head)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["tests"], ["t:base", "t:new"])

    def test_an_agent_commit_before_the_refresh_keeps_merge_head(self):
        base = "_echo/data/tests/owners/base.json"
        path = self.repo / base
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"tests": ["t:base"]}, indent=1) + "\n", encoding="utf-8")
        git(self.repo, "add", base)
        git(self.repo, "commit", "-q", "-m", "base catalog")
        self.flow.tests_info = lambda: {"base": base}
        def cli(*a, **k):
            if a[:2] == ("list", "--task"):
                return types.SimpleNamespace(returncode=0, stdout="[]", stderr="")
            if a[:2] == ("owners", "base"):
                path.write_text(json.dumps({"tests": ["t:base", "t:new"]}, indent=1) + "\n", encoding="utf-8")
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            self.fail(a)
        self.flow.tests_cli = cli
        agent_head = self.rev("HEAD")
        task = {"id": 8, "fields": {"chain": "chain/x", "merge_head": "older"}, "sections": []}
        self.flow.refresh_owners_base(task, self.repo)
        self.assertNotEqual(self.rev("HEAD"), agent_head)
        self.assertEqual(task["fields"]["merge_head"], "older")  # the agent's commits stay past merge_head

    def test_a_fresh_store_with_no_tests_commits_nothing(self):
        base = "_echo/data/tests/owners/base.json"
        stamp = "_echo/data/tests/owners/.format"
        self.flow.tests_info = lambda: {"base": base}
        def cli(*a, **k):
            if a[:2] == ("list", "--task"):
                return types.SimpleNamespace(returncode=0, stdout="[]", stderr="")
            if a[:2] == ("owners", "base"):
                p = self.repo / stamp
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text('{"format": 1}\n', encoding="utf-8")
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            self.fail(a)
        self.flow.tests_cli = cli
        head = self.rev("HEAD")
        task = {"id": 8, "fields": {"chain": "chain/x", "merge_head": head}, "sections": []}
        self.flow.refresh_owners_base(task, self.repo)
        self.assertEqual(self.rev("HEAD"), head)  # no base record, no commit
        self.assertFalse((self.repo / stamp).exists())  # the empty store's stamp is not left dirty
        self.assertEqual(task["fields"]["owners_head"], head)

    def test_a_failed_first_selection_changes_nothing_and_is_an_error(self):
        base = "_echo/data/tests/owners/base.json"
        self.flow.tests_info = lambda: {"base": base}
        asked = []
        def cli(*a, **k):
            if a[:2] == ("list", "--task"):
                return types.SimpleNamespace(returncode=1, stdout="", stderr="adapter broke")
            asked.append(a)
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        self.flow.tests_cli = cli
        task = {"id": 8, "fields": {"chain": "chain/x"}, "sections": []}
        with self.assertRaisesRegex(self.flow.FlowError, "tests list --task"):
            self.flow.refresh_owners_base(task, self.repo)
        self.assertEqual(asked, [])  # owners base never ran, no ownership changed
        self.assertNotIn("owners_head", task["fields"])

    def test_a_failed_second_selection_keeps_the_required_ids_persisted(self):
        base = "_echo/data/tests/owners/base.json"
        path = self.repo / base
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"tests": ["t:base"]}, indent=1) + "\n", encoding="utf-8")
        git(self.repo, "add", base)
        git(self.repo, "commit", "-q", "-m", "base catalog")
        self.flow.tests_info = lambda: {"base": base}
        lists = [0]
        def cli(*a, **k):
            if a[:2] == ("list", "--task"):
                lists[0] += 1
                if lists[0] == 1:
                    rows = [{"id": "t:task"}, {"id": "t:new"}]
                    return types.SimpleNamespace(returncode=0, stdout=json.dumps(rows), stderr="")
                return types.SimpleNamespace(returncode=1, stdout="", stderr="adapter broke")
            if a[:2] == ("owners", "base"):
                path.write_text(json.dumps({"tests": ["t:base", "t:new"]}, indent=1) + "\n", encoding="utf-8")
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            self.fail(a)
        self.flow.tests_cli = cli
        task = {"id": 8, "fields": {"chain": "chain/x"}, "sections": []}
        self.flow.refresh_owners_base(task, self.repo)
        self.assertIn("t:new", task["fields"]["owners_required"])  # kept, not erased by the failed listing
        self.assertEqual(task["fields"]["owners_head"], self.rev("HEAD"))

    def test_bring_dev_does_not_retry_a_pending_merge_it_did_not_resolve(self):
        calls = []
        self.flow.merging = lambda cwd: True
        self.flow.unmerged = lambda cwd: []
        self.flow.git = lambda *a, **k: calls.append(a) or ""
        self.assertEqual(self.flow.bring_dev(self.task, self.repo), [])
        self.assertFalse([a for a in calls if a[:1] == ("commit",)])  # left for the agent

    def test_a_base_json_conflict_without_a_tests_unit_is_left_to_the_agent_as_before(self):
        base = "_echo/data/tests/owners/base.json"
        self.base(base, "{\n \"tests\": [\n  \"t:base\"\n ]\n}\n")
        self.write(base, "{\n \"tests\": [\n  \"t:base\",\n  \"t:chain\"\n ]\n}\n")
        git(self.repo, "commit", "-q", "-am", "chain's base")
        self.on_dev(base, "{\n \"tests\": [\n  \"t:base\",\n  \"t:dev\"\n ]\n}\n")
        self.task["fields"].update({"post_merge": 9, "land": 10})
        session = self.by_script()
        self.assertEqual(session["agent_tags"], ["matt-flow"])  # handed to a spawned agent
        (spawn,) = [c for c in self.calls if c[0] == "spawn"]
        self.assertEqual(spawn[:2], ("spawn", "8"))
        (plan,) = [c for c in self.calls if c[:3] == ("section", "20", "merge plan")]
        self.assertIn(f"Left to you:\n- chain/x ({self.repo}): {base}", plan[3])
        self.assertTrue(self.flow.merging(self.repo))
        self.assertIn("<<<<<<<", (self.repo / base).read_text(encoding="utf-8"))

    def test_what_is_left_goes_to_a_spawned_agent_at_the_model_tag_of_its_files(self):
        self.base(self.hits, "")
        self.both(self.hits, "{\"chain\": 1}\n", "{\"dev\": 1}\n")
        self.task["fields"].update({"post_merge": 9, "land": 10})
        self.task["sections"] = [{"name": "description", "text": "d"}, {"name": "tests", "text": "red"}]
        self.write("a.txt", "one\nchain's two\nthree\n")
        git(self.repo, "commit", "-q", "-am", "chain's two")
        self.on_dev("a.txt", "one\ndev's two\nthree\n")
        session = self.by_script({"model_tags": [{"glob": "a.*", "model_tag": "low"}]})
        self.assertEqual(session["agent_tags"], ["matt-flow"])  # this one is done: the spawned one merges
        (spawn,) = [c for c in self.calls if c[0] == "spawn"]
        self.assertEqual(spawn[:2], ("spawn", "8"))
        self.assertEqual(spawn[spawn.index("--type") + 1], "merge-dev")
        self.assertEqual(spawn[spawn.index("--model-tag") + 1], "low")
        self.assertIn("spawned_by=8", spawn)
        self.assertIn("post_merge=9", spawn)
        self.assertIn("--label", spawn)
        (plan,) = [c for c in self.calls if c[:3] == ("section", "20", "merge plan")]
        self.assertIn(f"{self.hits}: both sides' lines", plan[3])
        self.assertIn(f"Left to you:\n- chain/x ({self.repo}): a.txt", plan[3])
        self.assertIn(("section", "20", "tests", "red"), self.calls)
        self.assertNotIn(("section", "20", "description", "d"), self.calls)
        self.assertFalse([c for c in self.calls if c[:3] == ("field", "9", "merge")])  # land follows resolved_by
        self.assertEqual(self.task["fields"]["resolved_by"], 20)
        self.assertTrue(self.flow.merging(self.repo))  # left as it is for the agent

    def test_a_made_file_left_with_other_conflicts_holds_one_side_not_markers(self):
        """Its commands run once the agent settled the sources; meanwhile they must be able to read it (a generator
        may read its own last output first)."""
        self.base("gen/record.json", "{\"v\": 0}\n")
        self.both("gen/record.json", "{\"v\": \"chain\"}\n", "{\"v\": \"dev\"}\n")
        self.write("a.txt", "one\nchain's two\nthree\n")
        git(self.repo, "commit", "-q", "-am", "chain's two")
        self.on_dev("a.txt", "one\ndev's two\nthree\n")
        self.by_script({"regenerate": {"paths": ["gen/*"], "run": [["python", "-c", "raise SystemExit(1)"]]}})
        self.assertEqual((self.repo / "gen/record.json").read_text(encoding="utf-8"), "{\"v\": \"chain\"}\n")
        self.assertIn("<<<<<<<", (self.repo / "a.txt").read_text(encoding="utf-8"))  # the source is the agent's
        (plan,) = [c for c in self.calls if c[:3] == ("section", "20", "merge plan")]
        self.assertIn("gen/record.json", plan[3])  # still listed: made again after the sources
        self.assertNotIn("failed", plan[3])  # its commands wait for the sources

    def test_unmatched_files_are_senior_and_many_conflicts_go_one_up(self):
        self.write("a.txt", "one\nchain's two\nthree\n")
        git(self.repo, "commit", "-q", "-am", "chain's two")
        self.on_dev("a.txt", "one\ndev's two\nthree\n")
        self.by_script({"default": "low", "escalate_hunks": 0})
        cfg = {**self.flow.MERGE_DEFAULTS, "default": "low", "escalate_hunks": 1}
        self.assertEqual(self.flow.merge_model_tag(self.repo, ["a.txt"], cfg), "low")
        (self.repo / "a.txt").write_text("<<<<<<< a\nx\n=======\ny\n>>>>>>> b\n" * 2, encoding="utf-8")
        self.assertEqual(self.flow.merge_model_tag(self.repo, ["a.txt"], cfg), "medium")
        self.assertEqual(self.flow.merge_model_tag(self.repo, ["a.txt"], self.flow.MERGE_DEFAULTS), "high")

    def test_a_spawned_merge_is_the_agent_s(self):
        self.task["fields"]["spawned_by"] = 7
        self.assertIsNone(self.by_script())

    def test_a_script_merge_that_came_back_goes_to_an_agent(self):
        self.task["fields"]["mechanical"] = "no conflicts"
        self.by_script()
        (spawn,) = [c for c in self.calls if c[0] == "spawn"]
        self.assertEqual(spawn[spawn.index("--model-tag") + 1], "high")
        self.assertFalse([a for a in spawn if a.startswith("mechanical=")])  # the session's fields stay here
        (plan,) = [c for c in self.calls if c[:3] == ("section", "20", "merge plan")]
        self.assertTrue(plan[3].startswith(self.flow.CAME_BACK))

    def test_the_merge_of_land_follows_a_handed_off_merge(self):
        shown = {"7": {"fields": {"merge": 8}}, "8": {"fields": {"resolved_by": 20}}, "20": {"id": 20, "fields": {}}}
        self.flow.tasks = lambda *a: shown[a[1]]
        self.assertEqual(self.flow.merge_of({"id": 7, **shown["7"]})["id"], 20)

    def test_a_merge_not_concluded_goes_back(self):
        self.conflict()
        self.assertFalse(self.flow.merge_ready(self.task, self.repo))
        text = self.sent_back()
        self.assertIn("The merge is not concluded", text)
        self.assertIn("a.txt", text)
        self.assertIn("Never take one side wholesale", text)

    def test_conflict_markers_committed_go_back(self):
        self.conflict()
        git(self.repo, "commit", "-q", "-am", "merged, markers and all")
        self.assertFalse(self.flow.merge_ready(self.task, self.repo))
        self.assertIn("Conflict markers are left in files that were in conflict", self.sent_back())

    def test_a_resolved_merge_is_ready(self):
        self.conflict()
        self.write("a.txt", "one\nchain's two\ndev's two\nthree\n")
        git(self.repo, "commit", "-q", "-am", "both twos")
        self.task["sections"] = [{"name": "merge", "text": "an earlier round"}]
        self.assertTrue(self.flow.merge_ready(self.task, self.repo))
        self.assertEqual(self.calls[-1], ("section", "8", "merge", "--remove"))  # its note settled

    def test_dev_s_commit_lost_by_a_reset_goes_back(self):
        self.on_dev("dev.txt", "dev\n")
        self.flow.bring_dev(self.task, self.repo)
        git(self.repo, "reset", "-q", "--hard", "HEAD^1")
        self.assertFalse(self.flow.merge_ready(self.task, self.repo))
        self.assertIn("is no longer in the chain's branch", self.sent_back())

    def resolved(self, text):
        self.write("a.txt", text)
        git(self.repo, "commit", "-q", "-am", "resolved")
        return self.flow.merge_ready(self.task, self.repo)

    def test_taking_dev_s_side_of_a_file_goes_back(self):
        self.conflict()
        self.assertFalse(self.resolved("one\ndev's two\nthree\n"))
        self.assertIn("a.txt: ends as the dev branch's version", self.sent_back())

    def test_a_line_the_chain_added_gone_goes_back(self):
        self.conflict()
        self.assertFalse(self.resolved("one\ndev's two\nthree\nfour\n"))
        self.assertIn("a.txt: lines the chain added are gone: chain's two", self.sent_back())

    def test_the_chain_s_version_winning_goes_back(self):
        self.conflict()
        git(self.repo, "checkout", "--ours", "a.txt")  # dev's change dropped without a marker
        git(self.repo, "commit", "-q", "-am", "ours")
        self.assertFalse(self.flow.merge_ready(self.task, self.repo))
        self.assertIn("a.txt: ends as the chain's version, the dev branch's change to it is gone", self.sent_back())

    def test_a_line_dev_added_gone_goes_back(self):
        self.conflict()
        self.assertFalse(self.resolved("one\nchain's two\nthree\nfour\n"))
        text = self.sent_back()
        self.assertIn("a.txt: lines the dev branch added are gone: dev's two", text)
        self.assertNotIn("lines the chain added", text)

    def test_changed_on_purpose_spares_both_sides(self):
        self.task["fields"]["changed_on_purpose"] = ["a.txt"]
        self.conflict()
        self.assertTrue(self.resolved("one\nboth twos, as one\nthree\n"))  # lines of both rewritten
        self.write("a.txt", "one\ndev's two\nthree\n")  # the chain's fix superseded by dev's
        git(self.repo, "commit", "-q", "-am", "dev's after all")
        self.assertEqual(self.flow.lost_changes(self.task, self.repo), [])
        del self.task["fields"]["changed_on_purpose"]
        self.assertEqual(self.flow.lost_changes(self.task, self.repo),
                         ["a.txt: ends as the dev branch's version, the chain's change to it is gone"])

    def test_dev_s_change_the_chain_holds_already_and_built_on_is_not_lost(self):
        self.on_dev("a.txt", "one\ndev's two\nthree\n")
        self.write("a.txt", "one\ndev's two\nthree\nchain's four\n")  # dev's change came in by a squash, no commit
        git(self.repo, "commit", "-q", "-am", "a work squashed in, dev's change and more")
        self.assertEqual(self.flow.bring_dev(self.task, self.repo), [])
        self.assertEqual(self.flow.lost_changes(self.task, self.repo), [])

    def test_dev_s_removal_undone_goes_back(self):
        self.write("a.txt", "one\ntwo\nthree\nchain's four\n")
        git(self.repo, "commit", "-q", "-am", "chain's four")
        self.on_dev("a.txt", "one\nthree\n")
        self.assertEqual(self.flow.bring_dev(self.task, self.repo), [])  # merged cleanly
        self.write("a.txt", "one\ntwo\nthree\nchain's four\n")  # then the agent put two back
        git(self.repo, "commit", "-q", "-am", "two again")
        self.assertEqual(self.flow.lost_changes(self.task, self.repo),
                         ["a.txt: ends as the chain's version, the dev branch's change to it is gone"])

    def test_a_file_only_the_chain_changed_kept_as_it_was_is_fine(self):
        self.on_dev("dev.txt", "dev\n")
        self.flow.bring_dev(self.task, self.repo)
        self.assertEqual(self.flow.lost_changes(self.task, self.repo), [])


class FlowFixture:
    """The flow on its stand-ins: the tasks, git, git_code, echo and subprocess stubs, and the test's
    helpers; MergeDevTests and AfterMergeTests share them (a changed stub lives here once)."""

    def setUp(self):
        self.flow = f = load_flow()
        self.calls, self.runs, self.tested, self.triggered, self.gits = [], [], [], [], []
        self.slot = str(self.temp_root())  # a folder that exists: its slot is released
        self.task = {"id": 8, "type": "merge-dev", "status": "done", "deps": [7], "sections": [],
                     "fields": {"slot": self.slot, "chain": "chain/login", "before": "aaa", "merge_head": "aaa"}}
        self.end = {"id": 7, "type": "chain-end", "fields": {"pr": "https://x/pr/1"}}
        self.others = []
        self.head, self.states, self.green, self.why, self.files = "aaa", ["OPEN"], True, None, []
        self.inside, self.brought, self.commit, self.trigger_code, self.fetch_code = [True], 0, "m1", 0, 0
        self.release_code = 0  # `slots release`: 3 another reservation's or free, 1 a genuine failure
        f.tasks = self.tasks
        f.settings = lambda: {}
        f.dev_branch = lambda: "develop"
        f.tests_info = lambda: TESTS
        f.has_origin = lambda cwd: False
        f.root = lambda: Path("main")
        f.worktree_of = lambda branch: None
        f.git = self.git
        f.git_code = self.git_code
        f.pr_state = lambda url: self.states.pop(0) if len(self.states) > 1 else self.states[0]
        f.merge_ready = lambda task, cwd: True
        f.contains = lambda cwd, commit: self.inside.pop(0) if len(self.inside) > 1 else self.inside[0]
        f.hand_in_tests = lambda task, cwd, fill=True, to=None: self.tested.append(fill) or self.green
        f.merge_pr = self.merge_pr
        f.merge_commit = lambda url: self.commit
        f.bring_dev = self.bring_dev
        f.slot_for = lambda *a: Path(self.slot)
        f.echo = self.echo
        f.subprocess = types.SimpleNamespace(run=self.subprocess_run)
        f.merged_dev = lambda chain, commit: (self.triggered.append([chain, commit])
                                              or ({"log": "log: boom"} if self.trigger_code else {}))
        f.time = types.SimpleNamespace(sleep=lambda s: self.calls.append(("sleep", s)))

    def tasks(self, *a):
        self.calls.append(a)
        if a[0] == "show":
            return self.task if a[1] == "8" else self.end
        if a[0] == "list":
            return [] if a[1:3] == ("--type", "release") else self.others  # no release under way
        return None

    def git(self, *a, **k):
        self.gits.append(a)
        return self.head if a[:1] == ("rev-parse",) else ""

    def git_code(self, *a, **k):
        return self.git_code_ok(*a, **k)

    def git_code_ok(self, *a, **k):
        """The flow's `git_code`: every ref is there, at HEAD's commit; a deletion works."""
        self.gits.append(a)
        if a[:1] == ("ls-remote",):
            return 0, f"{self.head}\t{a[-1]}", ""
        if a[:3] == ("rev-parse", "--verify", "--quiet"):
            return 0, self.head, ""
        return 0, "", ""

    def bring_dev(self, task, cwd):
        self.brought += 1
        return self.files

    def merge_pr(self, task, cwd, url):
        if isinstance(self.why, Exception):
            raise self.why
        return self.why

    def echo(self, *a, **k):
        self.runs.append(a)
        code = self.release_code if a[:2] == ("slots", "release") else 0
        stdout = "[]" if a[:2] == ("tests", "list") else ""
        return types.SimpleNamespace(returncode=code, stdout=stdout, stderr="")

    def subprocess_run(self, cmd, **k):  # fetching dev
        return types.SimpleNamespace(returncode=self.fetch_code, stdout="", stderr="fatal: no network")

    def failing_code(self, *prefix):
        """`git_code` of the flow, failing on calls that start with PREFIX: a real git failure after the merge."""
        def git_code(*a, **k):
            if a[:len(prefix)] == prefix:
                self.gits.append(a)
                return 1, "", "boom"
            return self.git_code_ok(*a, **k)
        return git_code

    def cleanup_stand_in(self):
        """after_merge's deletion seen alone: the steps before it done, both refs at the merged head, and a `git_code`
        whose refs the test moves (REFS) and whose deletions it makes fail."""
        self.task["fields"].update(actuality=True, fired="m1", merged_head="h1")
        self.flow.has_origin = lambda cwd: True
        self.refs = {"remote": "h1", "local": "h1"}
        self.push_code = self.update_code = 0
        self.codes = []
        self.flow.worktree_of = lambda branch: None
        self.flow.git_code = self.code

    def code(self, *a, **k):
        self.codes.append(a)
        if a[:1] == ("ls-remote",):
            at = self.refs.get("remote", "")
            return (0, f"{at}\t{a[-1]}", "") if at else (0, "", "")
        if a[:3] == ("rev-parse", "--verify", "--quiet"):
            at = self.refs.get("local", "")
            return (0, at, "") if at else (1, "", "")
        if a[:1] == ("push",):
            return self.push_code, "", "push boom"
        if a[:1] == ("update-ref",):
            return self.update_code, "", "update boom"
        return 0, "", ""

    def cleanup(self):
        return [c[3] for c in self.calls if c[:3] == ("section", "8", "cleanup")]

    def called(self, name):
        return [a for a in self.codes if a[:1] == (name,)]

    def finish(self):
        self.flow.finish_merge({"task": {"id": 8}})

    def moves(self):
        return [c for c in self.calls if c[0] == "move"]

    def field(self, name):
        return [json.loads(c[3]) for c in self.calls if c[:3] == ("field", "8", name)]

    def merged(self):
        return self.field("merged") == [True]


class MergeDevTests(FlowFixture, TestCase):
    """merge-dev's prepare and finish (the merge checked; its tests and its landing are post-merge-tests' and land's,
    AfterMergeTests) and what follows the merge, on stand-ins; one at a time is the key `dev`, the runner's
    (MattFlowKeysTests)."""

    # --- after the merge ---

    def test_after_the_merge_the_actuality_merge_says_conflicts(self):
        self.task["fields"]["conflicts"] = True
        self.flow.after_merge(self.task, "https://x/pr/1")
        self.assertEqual(self.runs, [("tests", "merged", "chain/login", "--into", "develop", "--conflicts")])
        self.assertEqual(self.field("actuality"), [True])
        self.assertEqual(self.field("fired"), ["m1"])

    def test_without_conflicts_the_plain_decay(self):
        self.flow.after_merge(self.task, "https://x/pr/1")
        self.assertEqual(self.runs, [("tests", "merged", "chain/login", "--into", "develop")])

    def test_the_event_is_written_down_before_the_branch_goes(self):
        self.flow.after_merge(self.task, "https://x/pr/1")
        sections = [c[3] for c in self.calls if c[:3] == ("section", "8", "merged-dev")]
        self.assertEqual(sections, ["matt-flow:merged-dev chain/login m1: calling",
                                    "matt-flow:merged-dev chain/login m1: done"])
        self.assertIn(("update-ref", "-d", "refs/heads/chain/login", "aaa"), self.gits)

    def test_without_the_merge_commit_from_gh_dev_s_head_says_so(self):
        self.commit, self.head = "", "d1"
        self.flow.after_merge(self.task, "https://x/pr/1")
        self.assertEqual(self.triggered[0][-1], "d1")
        section = [c for c in self.calls if c[:3] == ("section", "8", "merged-dev")][-1]
        self.assertIn("gh did not name the merge commit", section[3])

    def test_no_merge_commit_and_no_fetch_fires_nothing_and_keeps_the_branch(self):
        self.commit, self.fetch_code = "", 1
        self.flow.has_origin = lambda cwd: True
        self.flow.after_merge(self.task, "https://x/pr/1")
        self.assertEqual(self.triggered, [])
        (section,) = [c for c in self.calls if c[:3] == ("section", "8", "merged-dev")]
        self.assertIn("not fired", section[3])
        self.assertIn("python _echo/client/echo.py tasks move 8 open", section[3])
        self.assertEqual(self.field("fired"), [])
        self.assertFalse([a for a in self.gits if a[:1] == ("push",)])  # not deleted: the merge commit is unknown

    def test_a_failing_subscriber_is_written_down_and_the_merge_stands(self):
        self.trigger_code = 1
        self.flow.after_merge(self.task, "https://x/pr/1")
        section = [c for c in self.calls if c[:3] == ("section", "8", "merged-dev")][-1]
        self.assertIn("log failed; the merge stands", section[3])
        self.assertIn("matt-flow merged-dev chain/login m1", section[3])  # how to call them again
        self.assertIn("boom", section[3])
        self.assertEqual(self.field("fired"), ["m1"])
        self.assertEqual(self.moves(), [])

    def test_each_step_once(self):
        self.task["fields"].update(actuality=True, fired="m1")
        self.flow.after_merge(self.task, "https://x/pr/1")
        self.assertEqual((self.runs, self.triggered), ([], []))

    # --- the branch deletion: each ref once, only at the merged head ---

    def test_both_branches_are_deleted_and_the_notes_go(self):
        self.cleanup_stand_in()
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual((len(self.called("push")), len(self.called("update-ref"))), (1, 1))
        self.assertEqual((self.field("cleanup_remote"), self.field("cleanup_local")), ([True], [True]))
        self.assertIn(("section", "8", "cleanup", "--remove"), self.calls)

    def test_a_local_failure_is_retried_without_another_remote_delete(self):
        self.cleanup_stand_in()
        self.update_code = 1
        self.assertFalse(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual((self.field("cleanup_remote"), self.field("cleanup_local")), ([True], []))
        self.update_code = 0
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual(len(self.called("push")), 1)  # done once: a retry does not delete the remote again
        self.assertEqual(len(self.called("update-ref")), 2)
        self.assertEqual(self.field("cleanup_local"), [True])

    def test_a_remote_failure_is_retried_without_another_local_delete(self):
        self.cleanup_stand_in()
        self.push_code = 1
        self.assertFalse(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual((self.field("cleanup_remote"), self.field("cleanup_local")), ([], [True]))
        self.push_code = 0
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual(len(self.called("push")), 2)
        self.assertEqual(len(self.called("update-ref")), 1)  # done once: a retry does not delete it again

    def test_missing_branches_are_done(self):
        self.cleanup_stand_in()
        self.refs = {}
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual((self.called("push"), self.called("update-ref")), ([], []))
        self.assertEqual((self.field("cleanup_remote"), self.field("cleanup_local")), ([True], [True]))

    def test_a_remote_branch_that_moved_on_is_left(self):
        self.cleanup_stand_in()
        self.refs = {"remote": "h2"}  # not where the merge landed: someone's new work, never deleted
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual(self.called("push"), [])
        self.assertIn("origin/chain/login is at h2", self.cleanup()[-1])
        self.assertEqual(self.field("cleanup_remote"), [True])

    def test_a_local_branch_that_moved_on_is_left(self):
        self.cleanup_stand_in()
        self.refs = {"local": "h2"}
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual(self.called("update-ref"), [])
        self.assertIn("the local branch chain/login is at h2", self.cleanup()[-1])
        self.assertEqual(self.field("cleanup_local"), [True])

    def test_a_branch_still_checked_out_is_retried(self):
        self.cleanup_stand_in()
        self.flow.worktree_of = lambda branch: Path("/slots/9")
        self.assertFalse(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual(self.called("update-ref"), [])
        self.assertEqual((self.field("cleanup_remote"), self.field("cleanup_local")), ([True], []))
        self.assertIn("still checked out at", self.cleanup()[-1])
        self.flow.worktree_of = lambda branch: None  # the hold is gone: the retry deletes the branch
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual(len(self.called("update-ref")), 1)

    def test_the_merged_head_is_deleted_not_the_attempted_one(self):
        # a refused attempt recorded aaa; the PR was merged by hand at bbb: only bbb is ours to delete
        self.cleanup_stand_in()
        del self.task["fields"]["merged_head"]
        self.task["fields"]["attempted_head"] = "aaa"
        self.head = "bbb"  # the merge commit's second parent
        self.refs = {"remote": "bbb", "local": "bbb"}
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual((len(self.called("push")), len(self.called("update-ref"))), (1, 1))
        self.assertEqual(self.field("merged_head"), ["bbb"])  # verified, kept for a later retry

    def test_a_ref_at_the_attempted_head_only_is_left(self):
        self.cleanup_stand_in()
        del self.task["fields"]["merged_head"]
        self.task["fields"]["attempted_head"] = "aaa"
        self.head = "bbb"
        self.refs = {"local": "aaa"}  # never landed: bbb was merged
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual(self.called("update-ref"), [])
        self.assertIn("the local branch chain/login is at aaa", self.cleanup()[-1])

    def test_without_a_verifiable_merged_head_the_refs_are_left(self):
        self.cleanup_stand_in()
        del self.task["fields"]["merged_head"]
        self.commit = ""  # gh cannot name the merge commit: what landed is unknowable
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual((self.called("push"), self.called("update-ref")), ([], []))
        self.assertIn("the chain's branch is left", self.cleanup()[-1])

    def test_a_left_remote_keeps_its_note_after_the_local_retry(self):
        self.cleanup_stand_in()
        self.refs = {"remote": "h2", "local": "h1"}  # moved remote, our local
        self.update_code = 1
        self.assertFalse(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertIn("origin/chain/login is at h2", self.cleanup()[-1])
        self.update_code = 0
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertIn("origin/chain/login is at h2", self.cleanup()[-1])  # still said after the retry
        self.assertEqual(len(self.field("cleanup_remote_left")), 1)

    def test_a_left_local_keeps_its_note_after_the_remote_retry(self):
        self.cleanup_stand_in()
        self.refs = {"remote": "h1", "local": "h2"}  # ours remote, moved local
        self.push_code = 1
        self.assertFalse(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.push_code = 0
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertIn("the local branch chain/login is at h2", self.cleanup()[-1])
        self.assertEqual(len(self.field("cleanup_local_left")), 1)

    # --- prepare, the script session, finish-merge ---

    def prepare(self, **data):
        self.task["status"] = "work"
        self.task["fields"].update(post_merge=9, land=10)
        del self.task["fields"]["slot"]
        return self.flow.prepare_merge({"task": self.task, **data})

    def test_prepare_tells_the_agent_who_tests_and_who_lands_and_looks_at_no_other_merge(self):
        self.others = [{"id": 9, "type": "merge-dev", "status": "done", "fields": {"slot": "s9"}}]
        self.task["fields"]["spawned_by"] = 7  # an agent's merge, not the rail's
        out = self.prepare()
        self.assertIn("task #9 runs the chain's tests and task #10 merges its PR https://x/pr/1", out["input"])
        self.assertEqual(self.brought, 1)
        self.assertNotIn("list", [c[0] for c in self.calls])  # no other task is looked at: the key dev does

    def test_prepare_refuses_a_merge_without_its_land_task(self):
        self.task["status"] = "work"
        with self.assertRaisesRegex(self.flow.FlowError, "#8 names no land task"):
            self.flow.prepare_merge({"task": self.task})
        self.assertEqual(self.brought, 0)

    def test_a_retry_is_a_script_session(self):
        self.task["fields"]["retry"] = {"why": "status check", "wait": 120}
        out = self.prepare()
        self.assertEqual((out["agent_tags"], out["input"]), (["matt-flow"], "merge-dev"))
        self.assertEqual(self.brought, 0)

    def test_a_pr_merged_already_needs_no_agent(self):
        self.states = ["MERGED"]
        self.assertEqual(self.prepare()["agent_tags"], ["matt-flow"])

    def test_a_merged_task_keeps_the_stored_wait_for_its_cleanup_retry(self):
        # the cleanup set a wait; a prepare that resets it to 0 would burn every attempt at once
        self.task["fields"].update(merged=True, retry={"why": "the chain's branch could not be deleted", "wait": 60})
        out = self.prepare()
        self.assertEqual((out["agent_tags"], out["input"]), (["matt-flow"], "merge-dev"))
        self.assertEqual(self.field("retry")[-1], {"why": "the chain's branch could not be deleted", "wait": 60})

    def test_an_already_merged_pr_keeps_the_stored_wait(self):
        self.states = ["MERGED"]
        self.task["fields"]["retry"] = {"why": "the chain's branch could not be deleted", "wait": 120}
        self.prepare()
        self.assertEqual(self.field("retry")[-1], {"why": "the chain's branch could not be deleted", "wait": 120})

    def test_the_script_session_waits_then_hands_in(self):
        self.task["fields"]["retry"] = {"why": "x", "wait": 120}
        self.flow.retry_merge(8)
        self.assertEqual(self.calls[1:], [("sleep", 120.0), ("field", "8", "retry", "--remove"),
                                          ("move", "8", "done")])

    def test_the_finish_checks_the_merge_and_refreshes_owners_base(self):
        self.task["fields"].update(post_merge=9, land=10)
        checked = []
        self.flow.merge_ready = lambda task, cwd: checked.append(cwd) or True
        self.head = "bbb"  # moved: post-merge-tests tests it, not this finish
        self.finish()
        self.assertEqual(checked, [Path(self.slot)])
        self.assertEqual((self.tested, self.brought, self.moves()), ([], 0, []))
        self.assertEqual(self.runs, [("tests", "list", "--task", "--json", "--base", "develop"),
                                     ("tests", "owners", "base")])  # nothing new: no commit
        self.assertFalse([a for a in self.gits if a[:1] in (("add",), ("commit",))])  # no empty commit
        self.assertFalse(self.merged())
        self.assertNotIn(("field", "8", "slot", "--remove"), self.calls)  # the slot stays for tests and land

    def test_the_finish_commits_base_json_with_its_store_stamp_when_owners_base_added_tests(self):
        self.task["fields"].update(post_merge=9, land=10)
        base = TESTS["base"]
        stamp = "_echo/data/tests/owners/.format"
        stamp_path = Path(self.slot) / stamp
        stamp_path.parent.mkdir(parents=True, exist_ok=True)
        stamp_path.write_text('{"format": 1}\n', encoding="utf-8")
        calls = []
        head = ["aaa"]
        def fake_git(*a, **k):
            calls.append(a)
            if a[:1] == ("status",):
                return f" M {base}\n"
            if a[:1] == ("rev-parse",):
                return head[0]
            if a[:1] == ("commit",):
                head[0] = "ccc"
            return ""
        self.flow.git = fake_git
        self.finish()
        self.assertEqual(self.runs, [("tests", "list", "--task", "--json", "--base", "develop"),
                                     ("tests", "owners", "base"),
                                     ("tests", "list", "--task", "--json", "--base", "develop")])
        self.assertIn(("status", "--porcelain", "--", base), calls)
        self.assertIn(("add", "--", base, stamp), calls)
        self.assertIn(("commit", "-q", "-m", "#8 tests: owners base", "--", base, stamp), calls)
        self.assertEqual(self.field("merge_head"), ["ccc"])  # the script's commit is not the agent's

    def test_a_finish_that_sends_the_merge_back_does_not_run_owners_base(self):
        self.task["fields"].update(post_merge=9, land=10)
        self.flow.merge_ready = lambda task, cwd: False
        self.finish()
        self.assertEqual(self.runs, [])

    def test_without_a_tests_unit_the_finish_runs_no_owners_base(self):
        self.task["fields"].update(post_merge=9, land=10)
        self.flow.tests_info = lambda: None
        self.finish()
        self.assertEqual(self.runs, [])
        self.assertFalse([a for a in self.gits if a[:1] == ("status",)])

    def test_without_the_merge_s_folder_it_is_blocked_never_handed_on(self):
        self.task["fields"].update(post_merge=9, land=10)
        del self.task["fields"]["slot"]
        checked = []
        self.flow.merge_ready = lambda task, cwd: checked.append(cwd) or True
        self.finish()
        (move,) = self.moves()
        self.assertEqual(move[:3], ("move", "8", "blocked"))  # its tests would run on a fresh folder, not the merge
        self.assertIn("field slot", move[4])
        self.assertEqual(checked, [])


class AfterMergeTests(FlowFixture, TestCase):
    """post-merge-tests #9 and land #10 after merge-dev #8 (fields post_merge, land), on the flow's stand-ins:
    red or conflicts go back to merge-dev and open both again; retries and the attempts are theirs; land merges the
    tested commit and does what follows."""

    def setUp(self):
        super().setUp()
        self.task["fields"].update(post_merge=9, land=10, before="aaa", merge_head="aaa")
        self.task["type"] = "merge-dev"
        self.post = {"id": 9, "type": "post-merge-tests", "status": "work", "deps": [8], "sections": [],
                     "fields": {"chain": "chain/login", "merge": 8}}
        self.land = {"id": 10, "type": "land", "status": "open", "deps": [9], "sections": [],
                     "fields": {"chain": "chain/login", "merge": 8}}
        self.handed = []
        self.flow.hand_in_tests = lambda task, cwd, fill=True, to=None: (
            self.handed.append((task["id"], (to or task)["id"], fill)) or self.green)

    def tasks(self, *a):
        self.calls.append(a)
        if a[0] == "show":
            return {"8": self.task, "9": self.post, "10": self.land}.get(a[1], self.end)
        return None

    def field(self, tid, name):
        return [json.loads(c[3]) for c in self.calls if c[:3] == ("field", str(tid), name)]

    def run_land(self):
        self.post["status"], self.land["status"] = "done", "work"
        self.flow.run_land(10)

    def test_the_required_run_includes_the_tests_owners_base_took_out_of_the_task_selection(self):
        f = load_flow()  # the real hand_in_tests: FlowFixture's stand-in replaces it on self.flow
        selections = []
        contents, paths = [], []
        f.tests_info = lambda: TESTS
        f.settings = lambda: {}
        f.deep = lambda: False
        f.dev_branch = lambda: "develop"
        f.chain_base = lambda cwd, chain: f"origin/{chain}"
        f.marks_off = lambda cwd: []
        f.tasks = lambda *a: None
        f.fill_end = lambda *a: None
        def suite(cwd, *select, **kw):
            selections.append((select, kw))
            if select[:1] == ("--ids-file",):
                paths.append(Path(select[1]))
                contents.append(Path(select[1]).read_text(encoding="utf-8").split())
            return 0, ""
        f.suite = suite
        post = {"id": 9, "fields": {}, "sections": []}
        merge = {"id": 8, "fields": {"owners_required": ["t:new"]}, "sections": []}
        self.assertTrue(f.hand_in_tests(post, Path(self.slot), fill=False, to=merge))
        self.assertEqual(selections[0][0], ("--task",))
        self.assertEqual(selections[0][1]["base"], "origin/develop")
        self.assertEqual(selections[1][0][:1], ("--ids-file",))
        self.assertEqual(selections[1][0][2:], ("--allow-missing", "--own"))
        self.assertEqual(contents, [["t:new"]])
        self.assertFalse(paths[0].exists())  # the temp ids file is cleaned up

    def test_a_late_clean_dev_advance_refreshes_until_the_tree_is_refreshed(self):
        called = []
        self.flow.bring_dev = lambda task, cwd: []
        self.flow.git = lambda *a, **k: "bbb" if a[:2] == ("rev-parse", "HEAD") else ""
        self.flow.tests_info = lambda: TESTS
        def refresh(task, cwd):
            called.append(task["id"])
            if len(called) == 1:
                raise self.flow.FlowError("git fetch: no network")
            task["fields"]["owners_head"] = "bbb"
        self.flow.refresh_owners_base = refresh
        self.task["fields"]["owners_head"] = "aaa"
        with self.assertRaises(self.flow.FlowError):
            self.flow.bring_dev_refreshed(self.task, Path(self.slot))
        self.assertEqual(self.flow.bring_dev_refreshed(self.task, Path(self.slot)), [])  # same HEAD, retried
        self.assertEqual(called, [8, 8])
        self.assertEqual(self.flow.bring_dev_refreshed(self.task, Path(self.slot)), [])
        self.assertEqual(called, [8, 8])  # refreshed tree: no call

    # --- post-merge-tests ---

    def test_nothing_new_on_the_chain_runs_no_tests(self):
        self.flow.run_post(9)
        self.assertEqual(self.handed, [])
        self.assertEqual(self.moves(), [("move", "9", "done")])
        (result,) = [c[3] for c in self.calls if c[:3] == ("section", "9", "result")]
        self.assertIn("Nothing to test: aaa", result)

    def test_a_moved_chain_is_tested_in_this_task_for_merge_dev(self):
        self.head, self.task["fields"]["conflicts"] = "bbb", True
        self.flow.run_post(9)
        self.assertEqual(self.handed, [(9, 8, True)])  # the rounds are post-merge-tests', the work merge-dev's
        self.assertEqual(self.field(8, "tested"), ["bbb"])
        self.assertEqual(self.moves(), [("move", "9", "done")])

    def test_red_goes_back_to_merge_dev_and_opens_both_again(self):
        self.head, self.green = "bbb", False
        self.flow.hand_in_tests = lambda task, cwd, fill=True, to=None: self.flow.give_back(to, "tests", "red") or False
        self.flow.run_post(9)
        self.assertIn(("section", "8", "tests", "red"), self.calls)
        self.assertEqual(self.moves(), [("move", "8", "repeat"), ("move", "9", "open")])  # land: open, not started

    def test_a_dropped_one_is_not_moved(self):
        self.post["status"], self.land["status"] = "done", "dropped"
        self.flow.back_to_merge(self.task, "merge", "conflicts")
        self.assertEqual(self.moves(), [("move", "8", "repeat"), ("move", "9", "open")])  # done: runs again

    def test_dev_moving_with_conflicts_goes_back_to_merge_dev(self):
        self.files = ["a.txt"]
        self.flow.run_post(9)
        self.assertIn("with conflicts in:\na.txt", [c for c in self.calls if c[:3] == ("section", "8", "merge")][0][3])
        self.assertEqual(self.moves(), [("move", "8", "repeat"), ("move", "9", "open")])

    def test_dev_that_keeps_moving_retries_this_task_later(self):
        self.head, self.inside = "bbb", [False]
        self.flow.run_post(9)
        self.assertEqual(self.moves(), [("move", "9", "open")])
        self.assertEqual(len(self.field(9, "retry")), 1)
        self.assertEqual(self.field(8, "retry"), [])

    def test_git_failing_retries_and_the_fifth_time_blocks_with_what_failed(self):
        self.flow.bring_dev = lambda task, cwd: (_ for _ in ()).throw(self.flow.FlowError("git fetch: no network"))
        self.post["fields"]["merge_attempts"] = 4
        self.flow.run_post(9)
        (move,) = self.moves()
        self.assertEqual(move[:3], ("move", "9", "blocked"))
        self.assertIn("the chain's tests could not run on the dev branch 5 times", move[4])

    def test_a_retry_waits_first(self):
        self.post["fields"]["retry"] = {"why": "x", "wait": 30}
        self.flow.run_post(9)
        self.assertEqual(self.calls[1:3], [("sleep", 30.0), ("field", "9", "retry", "--remove")])

    def test_a_pr_in_dev_already_tests_nothing(self):
        self.states = ["MERGED"]
        self.flow.run_post(9)
        self.assertEqual((self.handed, self.brought, self.moves()), ([], 0, [("move", "9", "done")]))

    def test_both_are_script_sessions_land_in_the_root(self):
        post = self.flow.prepare_after({"task": self.post})
        self.assertEqual((post["cwd"], post["input"]), (self.slot, "post-merge-tests"))
        land = self.flow.prepare_after({"task": self.land})
        self.assertEqual((land["cwd"], land["input"]), ("main", "land"))

    def test_no_free_slot_for_a_slot_given_back_waits(self):
        self.flow.slot_for = lambda *a: "all slots are taken"
        self.assertEqual(self.flow.prepare_after({"task": self.post}), {"wait": "all slots are taken"})

    def test_a_task_without_its_merge_dev_is_an_error(self):
        del self.post["fields"]["merge"]
        with self.assertRaises(self.flow.FlowError):
            self.flow.prepare_after({"task": self.post})

    # --- land ---

    def test_land_merges_the_tested_commit_and_does_what_follows(self):
        self.task["fields"]["conflicts"] = True
        merged = []
        self.flow.merge_pr = lambda task, cwd, url: merged.append((task["id"], cwd, url))
        self.run_land()
        self.assertEqual(merged, [(8, Path(self.slot), "https://x/pr/1")])  # merge-dev's result, its slot
        self.assertEqual(self.field(8, "merged"), [True])
        self.assertIn(("field", "8", "slot", "--remove"), self.calls)
        self.assertIn(("slots", "release", "--slot", Path(self.slot).name, "--force", "--expect-task",
                       "merge-chain/login", "--expect-branch", "chain/login"), self.runs)
        self.assertIn(("tests", "merged", "chain/login", "--into", "develop", "--conflicts"), self.runs)  # merge-dev's
        self.assertEqual(self.field(10, "fired"), ["m1"])  # the steps after the merge are land's
        self.assertEqual(self.moves(), [("move", "10", "done")])

    def test_a_refusal_is_tried_later_on_land(self):
        self.why = "gh pr merge: Required status check \"ci\" is expected"
        self.run_land()
        self.assertEqual(self.moves(), [("move", "10", "open")])
        self.assertEqual((self.field(10, "merge_attempts"), self.field(8, "merge_attempts")), ([1], []))
        self.assertEqual(self.field(8, "merged"), [])

    def test_dev_moved_cleanly_reopens_the_tests_first(self):
        self.head = "ccc"  # not what post-merge-tests tested
        self.flow.merge_pr = lambda *a: self.fail("an untested commit must not land")
        self.run_land()
        self.assertEqual(self.moves(), [("move", "9", "open"), ("move", "10", "open")])
        self.assertEqual(self.field(10, "merge_attempts"), [1])

    def test_dev_moved_with_conflicts_goes_back_to_merge_dev(self):
        self.files = ["a.txt"]
        self.run_land()
        self.assertEqual(self.moves(), [("move", "8", "repeat"), ("move", "9", "open"), ("move", "10", "open")])

    def test_a_refusal_after_dev_moved_with_conflicts_goes_back_to_merge_dev(self):
        self.why = "gh pr merge: not mergeable"
        self.flow.bring_dev = lambda task, cwd: ["a.txt"] if self.brought else (setattr(self, "brought", 1) or [])
        self.run_land()
        self.assertIn("not mergeable", [c for c in self.calls if c[:3] == ("section", "8", "merge")][0][3])
        self.assertEqual(self.moves(), [("move", "8", "repeat"), ("move", "9", "open"), ("move", "10", "open")])

    def refused(self, why) -> list:
        self.why = why
        self.run_land()
        return self.moves()

    def test_the_wait_grows_with_the_attempts(self):
        self.land["fields"]["merge_attempts"] = 2
        self.assertEqual(self.refused("gh pr merge: status check"), [("move", "10", "open")])
        self.assertEqual(self.field(10, "retry")[0]["wait"], 180.0)
        self.assertNotIn("merge", [c[2] for c in self.calls if c[0] == "section"])  # no agent's round

    def test_a_permission_refusal_is_blocked_at_once(self):
        (move,) = self.refused("gh pr merge: GraphQL: viewer does not have permission to merge (403)")
        self.assertEqual(move[:3], ("move", "10", "blocked"))
        self.assertIn("a person fixes", move[4])
        self.assertEqual(self.brought, 1)  # only the look at dev before the merge

    def test_a_policy_or_a_repository_setting_is_blocked_at_once(self):
        for why in ("gh pr merge: the base branch policy prohibits the merge",
                    "gh pr merge: GraphQL: Merge commits are not allowed on this repository.",
                    "gh pr merge: GraphQL: This repository requires a linear history."):
            self.calls.clear()
            self.assertEqual([m[:3] for m in self.refused(why)], [("move", "10", "blocked")], why)
            said = next(c[3] for c in self.calls if c[:3] == ("section", "10", "merge"))
            self.assertIn(why, said)

    def test_a_merge_queue_blocks_at_once_and_names_the_way_out(self):
        # gh queues the PR where the base branch requires a merge queue: merge_pr names it QUEUED
        (move,) = self.refused("gh pr merge: " + self.flow.QUEUED.format(state="OPEN"))
        self.assertEqual(move[:3], ("move", "10", "blocked"))
        self.assertIn("merge queue", move[4])
        self.assertIn("a person merges the PR", move[4])
        said = next(c[3] for c in self.calls if c[:3] == ("section", "10", "merge"))
        self.assertIn("the PR was queued", said)

    def test_a_head_pushed_meanwhile_is_tried_later(self):
        moves = self.refused("gh pr merge: GraphQL: Head branch was modified. Review and try the merge again.")
        self.assertEqual((moves, len(self.field(10, "retry"))), ([("move", "10", "open")], 1))

    def test_git_or_gh_failing_is_tried_later(self):
        self.assertEqual(self.refused(self.flow.FlowError("git push: could not resolve host")), [("move", "10", "open")])
        self.assertIn("could not resolve host", self.field(10, "retry")[0]["why"])
        self.assertEqual(self.field(8, "merged"), [])

    def test_a_pr_merged_already_only_does_what_follows(self):
        self.states = ["MERGED"]
        self.flow.merge_pr = lambda *a: self.fail("merged already")
        self.run_land()
        self.assertEqual(self.triggered, [["chain/login", "m1"]])
        self.assertEqual(self.moves(), [("move", "10", "done")])

    def test_no_pr_blocks_land(self):
        self.end["fields"] = {}
        self.run_land()
        (move,) = self.moves()
        self.assertEqual(move[:3], ("move", "10", "blocked"))

    def test_the_fifth_refusal_blocks_land(self):
        self.why, self.land["fields"]["merge_attempts"] = "gh pr merge: status check", 4
        self.run_land()
        (move,) = self.moves()
        self.assertEqual(move[:3], ("move", "10", "blocked"))
        self.assertIn("could not be merged 5 times", move[4])
        self.assertEqual(self.field(8, "merged"), [])

    def test_no_holder_or_gate_is_left_the_keys_do_it(self):
        for name in ("merge_holder", "release_gate", "release_holder", "HOLDING", "waiting"):
            self.assertFalse(hasattr(self.flow, name), name)

    def test_a_closed_pr_blocks_land(self):
        self.states = ["CLOSED"]
        self.run_land()
        self.assertEqual(self.moves()[0][:3], ("move", "10", "blocked"))

    def test_a_land_cut_short_does_only_what_is_left(self):
        self.task["fields"]["merged"] = True
        self.land["fields"].update(actuality=True)
        self.flow.merge_pr = lambda *a: self.fail("merged already")
        self.run_land()
        self.assertFalse([r for r in self.runs if r[:1] == ("tests",)])  # the actuality merge ran before
        self.assertEqual(self.field(10, "fired"), ["m1"])
        self.assertEqual(self.moves(), [("move", "10", "done")])

    def test_a_cleanup_that_fails_keeps_land_open_for_it(self):
        # merged; only the branch deletion failed: land runs again for that, it is not moved done
        self.flow.git_code = self.failing_code("update-ref", "-d")
        self.run_land()
        self.assertEqual(self.field(8, "merged"), [True])
        self.assertIn(("move", "10", "open"), self.moves())
        self.assertNotIn(("move", "10", "done"), self.moves())
        self.assertEqual(self.field(10, "cleanup_attempts"), [1])  # a step of its own, not the merge's attempts
        note = next(c[3] for c in self.calls if c[:3] == ("section", "10", "cleanup"))
        self.assertIn("its cleanup is not done", note)
        self.assertEqual(self.field(10, "fired"), ["m1"])  # what came before it ran once

    def test_the_retry_deletes_the_branch_and_settles_the_note(self):
        self.flow.git_code = self.failing_code("update-ref", "-d")
        self.run_land()
        self.flow.git_code = self.git_code  # the retry: merged already, the deletion works now
        self.flow.run_land(10)
        self.assertIn(("section", "10", "cleanup", "--remove"), self.calls)
        self.assertIn(("move", "10", "done"), self.moves())
        self.assertEqual(self.runs.count(("tests", "merged", "chain/login", "--into", "develop")), 1)  # not again
        self.assertEqual(len([a for a in self.gits if a[:1] == ("update-ref",)]), 2)  # failed once, then deleted

    def test_the_fifth_cleanup_failure_blocks_land(self):
        self.flow.git_code = self.failing_code("update-ref", "-d")
        self.land["fields"]["cleanup_attempts"] = 4
        self.run_land()
        (move,) = self.moves()
        self.assertEqual(move[:3], ("move", "10", "blocked"))
        self.assertIn("the chain's branch could not be deleted 5 times", move[4])
        self.assertEqual(self.field(8, "merged"), [True])  # the merge stands

    def test_a_slot_that_still_holds_the_branch_keeps_land_open(self):
        self.flow.worktree_of = lambda branch: Path(self.slot)
        self.run_land()
        self.assertEqual(self.field(8, "merged"), [True])
        self.assertEqual(self.moves(), [("move", "10", "open")])
        self.assertEqual(self.field(10, "cleanup_attempts"), [1])
        self.assertIn(("slots", "release", "--slot", Path(self.slot).name, "--force", "--expect-task",
                       "merge-chain/login", "--expect-branch", "chain/login"), self.runs)
        self.assertNotIn(("field", "8", "slot", "--remove"), self.calls)  # kept for the retry
        self.assertEqual(self.field(10, "fired"), [])  # after_merge is not reached

    def test_a_slot_whose_folder_is_gone_is_released_by_its_number(self):
        # gh 2.104's --delete-branch removed the worktree holding the chain's branch: the reservation must still go
        self.task["fields"]["slot"] = self.slot = str(Path(self.slot) / "gone" / "3")
        self.run_land()
        self.assertIn(("slots", "release", "--slot", "3", "--force", "--expect-task", "merge-chain/login",
                       "--expect-branch", "chain/login"), self.runs)
        self.assertIn(("field", "8", "slot", "--remove"), self.calls)

    def test_land_frees_the_slot_on_the_retry_when_merged_already(self):
        self.task["fields"]["merged"] = True
        self.flow.worktree_of = lambda branch: Path(self.slot)
        self.post["status"] = "done"
        self.flow.run_land(10)
        self.assertEqual(self.moves(), [("move", "10", "open")])
        self.flow.worktree_of = lambda branch: None
        self.flow.run_land(10)
        self.assertIn(("field", "8", "slot", "--remove"), self.calls)
        self.assertIn(("move", "10", "done"), self.moves())

    def test_a_reassigned_slot_is_not_released_and_land_finishes(self):
        self.task["fields"]["merged"] = True  # the merge landed; only the slot field is stale
        self.release_code = 3
        self.post["status"] = "done"
        self.flow.run_land(10)
        self.assertIn(("field", "8", "slot", "--remove"), self.calls)
        self.assertIn(("move", "10", "done"), self.moves())  # the slot is another task's: not ours to wait for

    def test_a_release_failure_for_another_reason_keeps_land_open(self):
        self.task["fields"]["merged"] = True
        self.release_code = 1
        self.post["status"] = "done"
        self.flow.run_land(10)
        self.assertEqual(self.moves(), [("move", "10", "open")])
        self.assertEqual(self.field(10, "cleanup_attempts"), [1])
        self.assertNotIn(("field", "8", "slot", "--remove"), self.calls)
        self.assertEqual(self.field(10, "fired"), [])  # after_merge waits


def load_refresh():
    """refresh.py, fresh, over a fresh flow (the module it imports as `flow`)."""
    refresh = fresh("refresh")
    refresh.flow = load_flow()
    return refresh


class MergePrCommandTests(TestCase):
    """`merge_pr` alone: what it hands to git and gh - the chain's branch pushed, gh merging it with a merge commit,
    the commit tested here matched, never `--delete-branch`, merge-dev's result as the merge commit's body. A nonzero
    once the PR is MERGED is cleanup, not a refused merge: written down on the task; a zero exit with the PR open is
    a merge queue."""

    def setUp(self):
        self.flow = f = load_flow()
        self.runs, self.calls = [], []
        f.has_origin = lambda cwd: True
        f.root = lambda: Path("main")
        f.git = lambda *a, **k: "h1"
        f.gh = lambda: ["gh"]
        f.gh_account = types.SimpleNamespace(env=lambda root: {})
        f.tasks = self.tasks
        f.subprocess = types.SimpleNamespace(run=self.spawn)
        self.task = {"id": 8, "fields": {"chain": "chain/login"}}

    def tasks(self, *a):
        self.calls.append(a)
        return {"id": 8, "fields": {}, "sections": [{"name": "result", "text": "merged cleanly"}]}

    def cleanup(self) -> list[str]:
        return [c[3] for c in self.calls if c[:3] == ("section", "8", "cleanup")]

    def spawn(self, cmd, **k):
        self.runs.append(cmd)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    def test_the_chain_is_merged_with_a_merge_commit_and_gh_deletes_nothing(self):
        self.flow.pr_state = lambda url: "MERGED"
        self.assertIsNone(self.flow.merge_pr(self.task, Path("slot"), "https://x/pr/1"))
        push, merge = self.runs
        self.assertEqual(push, ["git", "push", "-q", "origin", "HEAD:refs/heads/chain/login"])
        self.assertEqual(merge[:4], ["gh", "pr", "merge", "https://x/pr/1"])
        self.assertIn("--merge", merge)
        self.assertNotIn("--squash", merge)
        self.assertEqual(merge[merge.index("--match-head-commit") + 1], "h1")  # only the commit tested lands
        self.assertNotIn("--delete-branch", merge)  # a newer gh would remove the slot's worktree: the steps delete
        self.assertEqual(merge[merge.index("--body") + 1], "merged cleanly")  # merge-dev's result
        self.assertEqual(self.cleanup(), [])  # a clean merge leaves no note

    def gh_fails(self, state: str, said: str = "GraphQL: boom") -> None:
        """gh says SAID and exits 1 (a refusal, or the local branch it could not delete); the push works."""
        self.flow.pr_state = lambda url: state
        def spawn(cmd, **k):
            return types.SimpleNamespace(returncode=1 if cmd[0] == "gh" else 0, stdout="",
                                         stderr=said if cmd[0] == "gh" else "")
        self.flow.subprocess = types.SimpleNamespace(run=spawn)

    def test_a_refused_merge_is_reported(self):
        self.gh_fails("OPEN")
        self.assertIn("GraphQL: boom", self.flow.merge_pr(self.task, Path("slot"), "https://x/pr/1"))
        self.assertEqual(self.cleanup(), [])  # a refusal, not a merge to write down

    def test_a_zero_exit_with_the_pr_still_open_is_a_merge_queue(self):
        self.flow.pr_state = lambda url: "OPEN"
        why = self.flow.merge_pr(self.task, Path("slot"), "https://x/pr/1")
        self.assertIn("merge queue", why)
        self.assertTrue(self.flow.MERGE_QUEUE.search(why))  # merge_refused blocks it for a person
        self.assertEqual([c for c in self.calls if c[:3] == ("field", "8", "merged_head")], [])

    def test_gh_unable_to_tell_the_state_keeps_a_zero_exit_a_merge(self):
        self.flow.pr_state = lambda url: ""
        self.assertIsNone(self.flow.merge_pr(self.task, Path("slot"), "https://x/pr/1"))

    def test_a_merge_that_fails_for_another_reason_after_the_merge_is_reported(self):
        self.gh_fails("MERGED", "failed to delete remote branch: the network")  # merged, but not only the slot's
        self.assertIsNone(self.flow.merge_pr(self.task, Path("slot"), "https://x/pr/1"))
        (note,) = self.cleanup()
        self.assertIn("the network", note)


class AcceptTests(TestCase):
    """`accept`: an owner check's PR merged into the chain with a merge commit. The slot is freed first, by its
    number; gh only merges and the work's branch is deleted by matt-flow. A nonzero once the PR is MERGED is cleanup,
    not a refusal: written down and the chain goes on."""

    def setUp(self):
        self.flow = f = load_flow()
        self.calls = []
        self.state, self.code, self.said = "OPEN", 0, ""
        f.root = lambda: Path("main")
        f.gh = lambda: ["gh"]
        f.gh_account = types.SimpleNamespace(env=lambda root: {})
        f.echo = self.echo
        f.tasks = self.tasks
        f.pr_state = lambda url: self.state
        f.subprocess = types.SimpleNamespace(run=self.spawn)  # never `run`: that is unittest's own
        f.root = lambda: Path("main")
        self.deleted, self.trouble = [], ([], [])
        f.cleanup_branch = lambda task, name, head, main: self.deleted.append((name, head, main)) or self.trouble
        self.gh = []
        self.work = {"id": 7, "fields": {"pr": "https://x/pr/1", "slot": "/clone.slots/9"}}

    def echo(self, *a, **k):
        self.calls.append(a)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    def tasks(self, *a):
        self.calls.append(a)
        return None

    def spawn(self, cmd, **k):
        self.gh.append(cmd)
        if cmd[1:3] == ["pr", "view"]:
            return types.SimpleNamespace(returncode=0, stdout='{"headRefName": "task/7", "headRefOid": "w1"}',
                                         stderr="")
        return types.SimpleNamespace(returncode=self.code, stdout="", stderr=self.said)

    def field(self, name):
        return [c[3] for c in self.calls if c[:3] == ("field", "7", name)]

    def cleanup(self):
        return [c[3] for c in self.calls if c[:3] == ("section", "7", "cleanup")]

    def test_a_clean_merge_takes_the_work(self):
        self.state = "MERGED"
        self.flow.accept(self.work)
        self.assertEqual((self.field("merged"), self.cleanup()), (["true"], []))
        # the slot by its number, from the main checkout, before the merge; gh only merges; the branch goes here
        self.assertEqual(self.calls[0], ("slots", "release", "--slot", "9", "--force"))
        merge = next(c for c in self.gh if c[1:3] == ["pr", "merge"])
        self.assertNotIn("--delete-branch", merge)
        self.assertEqual(self.deleted, [("task/7", "w1", Path("main"))])

    def test_a_slot_whose_folder_is_gone_is_released_all_the_same(self):
        self.state = "MERGED"
        self.work["fields"]["slot"] = str(Path(tempfile.gettempdir()) / "no-such-slots" / "4")
        self.flow.accept(self.work)
        self.assertIn(("slots", "release", "--slot", "4", "--force"), self.calls)

    def test_a_branch_left_is_written_down_and_the_work_takes_it(self):
        self.state = "MERGED"
        self.trouble = (["git push --delete origin task/7: denied"], [])
        self.flow.accept(self.work)
        self.assertEqual(self.field("merged"), ["true"])
        (note,) = self.cleanup()
        self.assertIn("denied", note)

    def test_a_refused_merge_is_an_error(self):
        self.code, self.said = 1, "GraphQL: boom"
        with self.assertRaises(self.flow.FlowError) as caught:
            self.flow.accept(self.work)
        self.assertIn("GraphQL: boom", str(caught.exception))
        self.assertEqual(self.field("merged"), [])

    def test_a_nonzero_after_the_merge_is_written_down_and_the_work_takes_it(self):
        self.state, self.code = "MERGED", 1
        self.said = "GraphQL: something after the merge"
        self.flow.accept(self.work)
        self.assertEqual(self.field("merged"), ["true"])
        (note,) = self.cleanup()
        self.assertIn("something after the merge", note)
        self.assertEqual(self.deleted, [("task/7", "w1", Path("main"))])  # its branch goes all the same


class TestsRefreshTests(TestCase):
    """The tests-refresh task: what a matt-flow:merged-dev drafts (a refresh, "make the tests faster"), and the refresh's
    run (only the filler, on dev's head, its runs handed to dev without decay)."""

    FILLER = ("filler: 3 test(s) by the lowest actuality on develop, shuffled\n"
              "filler at abc123: 3 ran, 2 to fix (never red)\n"
              "  failed: py:a.T.test_x\n"
              "  flaky: py:a.T.test_y (failed with the others, passed alone; its runner ignores the order)\n")

    def setUp(self):
        self.refresh = load_refresh()
        self.flow = f = self.refresh.flow
        self.calls, self.runs, self.answers, self.listed, self.rows, self.gits = [], [], [], [], [], []
        self.git_fails = None
        self.task = {"id": 12, "type": "tests-refresh", "status": "work", "fields": {"slot": "slot12"}, "sections": []}
        f.tasks = self.tasks
        f.settings = lambda: {}
        f.deep = lambda: True  # test_deep_performance on: speeds pick the filler pool, slow suites make drafts
        f.tests_info = lambda: TESTS
        f.echo = self.echo
        f.git = self.git
        f.has_origin = lambda cwd: True
        f.dev_branch = lambda: "develop"
        f.worktree_of = lambda branch: None

    def git(self, *a, **k):
        self.gits.append(a)
        if self.git_fails and a[:1] == (self.git_fails,):
            raise self.flow.FlowError("git " + " ".join(a) + ": fatal: Not possible to fast-forward")
        return "abc123"

    def echo(self, *a, **k):
        self.runs.append((a, k))
        if a[:2] == ("tests", "list"):
            return types.SimpleNamespace(returncode=0, stdout=json.dumps(self.rows), stderr="")
        code, out = self.answers.pop(0) if self.answers else (0, "")
        return types.SimpleNamespace(returncode=code, stdout=out, stderr="")

    def tasks(self, *a):
        self.calls.append(a)
        if a[0] == "show":
            return self.task
        if a[0] == "list":
            return self.listed
        if a[0] == "add":
            return {"id": 100 + len([c for c in self.calls if c[0] == "add"])}
        if a[0] == "section" and a[1] == "12" and len(a) == 4:  # the task's own sections are read back
            self.task["sections"] = [s for s in self.task["sections"] if s["name"] != a[2]] + [
                {"name": a[2], "text": a[3]}]
        return None

    def row(self, name, actuality=0.0, speed="fast", median=1.0, problems=()):
        return {"id": f"py:{name}", "speed": speed, "median": median, "actuality": actuality,
                "problems": list(problems)}

    def other(self, title, status, kind="task", updated="2026-12-10T00:00:00+00:00"):
        return {"id": 5, "title": title, "status": status, "type": kind, "updated": updated}

    def adds(self):
        return [c for c in self.calls if c[0] == "add"]

    def moves(self):
        return [c for c in self.calls if c[0] == "move"]

    def filler_run(self):
        return next(r for r in self.runs if r[0][:2] == ("tests", "run"))

    def merged(self, chain="chain/login", commit="m1"):
        self.refresh.merged_dev(shared_api(), {"chain": chain, "commit": commit})

    # --- what a merge into dev drafts ---

    def test_stale_tests_make_a_draft_refresh_task_without_a_model_tag(self):
        self.rows = [self.row("a", 0.5), self.row("b", 0.6), self.row("c", 0.0, "slow")]
        self.merged()
        (add,) = self.adds()
        self.assertEqual(add[1], "tests refresh: 2 test(s) at or below 0.5 on develop")
        self.assertEqual(add[add.index("--type") + 1], "tests-refresh")
        self.assertNotIn("--model-tag", add)  # it brings its own model: none
        self.assertIn("commit m1", add[add.index("--body") + 1])
        self.assertEqual(self.runs[0][0], ("tests", "list", "--json"))  # actuality on dev: the list's default
        self.assertEqual([c for c in self.calls if c[0] == "list"], [("list",)])  # the tasks are read once

    def test_tests_the_filler_cannot_pick_do_not_count(self):
        self.rows = [self.row("a", 0.0, "very-slow"), self.row("b", 0.0, None), self.row("c", 0.0, problems=["no tag"]),
                     self.row("d", 0.9)]
        self.merged()
        self.assertEqual(self.adds(), [])

    def test_a_refresh_task_in_the_pool_holds_the_next_one_back(self):
        self.rows = [self.row("a", 0.1)]
        for status in ("draft", "open", "work", "repeat"):
            self.listed = [self.other("tests refresh", status, "tests-refresh")]
            self.merged()
        self.assertEqual(self.adds(), [])

    def test_a_blocked_or_finished_refresh_does_not_hide_stale_tests(self):
        self.rows = [self.row("a", 0.1)]
        for status in ("blocked", "done"):  # blocked: a failed run, nobody's work in progress
            self.listed = [self.other("tests refresh", status, "tests-refresh")]
            self.merged()
        self.assertEqual(len(self.adds()), 2)

    def test_a_dropped_draft_is_not_made_again_for_a_while(self):
        self.rows = [self.row("a", 0.1)]
        lately = datetime.now(timezone.utc).isoformat()
        self.listed = [self.other("tests refresh", "dropped", "tests-refresh", lately)]
        self.merged()
        self.assertEqual(self.adds(), [])  # "not now", not "ask again after the next merge"
        self.listed = [self.other("tests refresh", "dropped", "tests-refresh", "2020-01-01T00:00:00+00:00")]
        self.merged()
        self.assertEqual(len(self.adds()), 1)  # long ago

    def test_the_pause_is_a_setting(self):
        self.rows = [self.row("a", 0.1)]
        self.flow.settings = lambda: {"draft_pause_hours": 0}
        self.listed = [self.other("tests refresh", "dropped", "tests-refresh")]
        self.merged()
        self.assertEqual(len(self.adds()), 1)

    def test_no_stale_tests_no_draft(self):
        self.rows = [self.row("a", 0.6), self.row("b", 1.0)]
        self.merged()
        self.assertEqual(self.adds(), [])

    def test_without_a_tests_unit_nothing_is_asked(self):
        self.flow.tests_info = lambda: None
        self.merged()
        self.assertEqual((self.runs, self.calls), ([], []))

    def test_a_failing_test_list_says_why(self):
        self.echo = lambda *a, **k: types.SimpleNamespace(returncode=2, stdout="", stderr="usage: tests list: boom")
        self.flow.echo = self.echo
        with self.assertRaises(self.flow.FlowError) as e:
            self.merged()
        self.assertIn("`tests list --json` failed: usage: tests list: boom", str(e.exception))
        self.assertEqual(self.adds(), [])

    def test_output_that_is_no_json_says_why(self):
        self.flow.echo = lambda *a, **k: types.SimpleNamespace(returncode=0, stdout="Traceback ...", stderr="")
        with self.assertRaises(self.flow.FlowError) as e:
            self.merged()
        self.assertIn("Traceback", str(e.exception))

    def test_fast_and_medium_over_70_percent_of_the_release_budget_draft_make_them_faster(self):
        self.rows = [self.row("a", 1.0, "fast", 700.0), self.row("b", 1.0, "medium", 561.0),
                     self.row("c", 1.0, "slow", 900.0)]  # 1261s of 1800s (slow is not counted)
        self.merged()
        (add,) = self.adds()
        self.assertEqual(add[1], "make the tests faster")
        self.assertEqual(add[add.index("--model-tag") + 1], "medium")
        self.assertNotIn("--type", add)
        body = add[add.index("--body") + 1]
        self.assertIn("1261s", body)
        self.assertIn("- py:a: 700.0s", body)
        self.assertNotIn("py:c", body)

    def test_at_70_percent_it_is_still_fast_enough(self):
        self.rows = [self.row("a", 1.0, "fast", 1000.0), self.row("b", 1.0, "medium", 260.0)]  # 1260s = 70%
        self.merged()
        self.assertEqual(self.adds(), [])

    def test_the_release_budget_is_a_setting(self):
        self.flow.settings = lambda: {"budget_release": 100}
        self.rows = [self.row("a", 1.0, "fast", 71.0)]
        self.merged()
        self.assertEqual([a[1] for a in self.adds()], ["make the tests faster"])

    def test_the_release_runs_in_parallel_so_the_sum_is_divided(self):
        self.rows = [self.row("a", 1.0, "fast", 1500.0)]
        self.flow.settings = lambda: {"release_parallel": 2}  # 750s of 1800s
        self.merged()
        self.assertEqual(self.adds(), [])
        self.flow.settings = lambda: {"release_parallel": 1}
        self.merged()
        self.assertEqual(len(self.adds()), 1)

    def test_one_make_the_tests_faster_while_it_is_not_gone(self):
        self.rows = [self.row("a", 1.0, "fast", 1500.0)]
        for status in ("draft", "blocked"):
            self.listed = [self.other("make the tests faster", status)]
            self.merged()
        self.assertEqual(self.adds(), [])
        self.listed = [self.other("make the tests faster", "done")]
        self.merged()
        self.assertEqual(len(self.adds()), 1)

    def test_a_dropped_make_the_tests_faster_is_not_made_again_at_once(self):
        self.rows = [self.row("a", 1.0, "fast", 1500.0)]
        self.listed = [self.other("make the tests faster", "dropped")]  # updated: at the start of the day
        self.flow.settings = lambda: {"draft_pause_hours": 1e6}
        self.merged()
        self.assertEqual(self.adds(), [])

    def test_both_drafts_in_one_merge(self):
        self.rows = [self.row("a", 0.0, "fast", 1500.0)]
        self.merged()
        self.assertEqual([a[1] for a in self.adds()],
                         ["tests refresh: 1 test(s) at or below 0.5 on develop", "make the tests faster"])

    def test_deep_performance_off_drafts_no_make_them_faster_and_counts_slow_stale_tests(self):
        self.flow.deep = lambda: False
        self.rows = [self.row("a", 0.0, "fast", 1500.0), self.row("c", 0.0, "very-slow", 900.0)]
        self.merged()
        self.assertEqual([a[1] for a in self.adds()], ["tests refresh: 2 test(s) at or below 0.5 on develop"])

    def test_the_handler_and_the_type_are_the_unit_s(self):
        unit = json.loads((SOURCE / "unit.json").read_text(encoding="utf-8"))
        self.assertIn({"id": "refresh", "run": "refresh:merged_dev"}, unit["contrib"]["matt-flow:merged-dev"])
        (kind,) = [c["value"] for c in unit["contrib"]["tasks:types"] if c["id"] == "tests-refresh"]
        self.assertEqual(kind["agent_tags"], ["matt-flow"])  # no model_tag needed: it runs without a model
        self.assertEqual(kind["command"], "step")
        self.assertEqual(module("matt-flow.cli").SESSIONS["tests-refresh"].__name__, "run_refresh")

    # --- the refresh's run ---

    def test_prepare_gives_a_slot_on_its_own_branch_at_dev(self):
        got = []
        self.flow.slot_for = lambda name, branch, base: got.append((name, branch, base)) or Path("slot12")
        out = self.refresh.prepare_refresh({"task": {"id": 12}})
        self.assertEqual(got, [("refresh12", "refresh/12", "develop")])
        self.assertEqual((out["cwd"], out["input"]), (str(Path("slot12")), "tests-refresh"))
        self.assertNotIn("model_tag", out)
        self.assertIn(("field", "12", "slot", json.dumps(str(Path("slot12")))), self.calls)

    def test_prepare_waits_when_all_slots_are_taken(self):
        self.flow.slot_for = lambda *a: "all slots are taken"
        self.assertEqual(self.refresh.prepare_refresh({"task": {"id": 12}}), {"wait": "all slots are taken"})

    def test_prepare_refuses_without_a_tests_unit_before_taking_a_slot(self):
        self.flow.tests_info = lambda: None
        self.flow.slot_for = lambda *a: self.fail("a slot was taken")
        with self.assertRaisesRegex(self.flow.FlowError, "no test adapter"):
            self.refresh.prepare_refresh({"task": {"id": 12}})

    def test_the_run_is_only_the_filler_on_dev_s_head_within_the_budget(self):
        self.answers = [(0, self.FILLER)]
        self.refresh.run_refresh(12)
        args, kwargs = self.filler_run()
        self.assertEqual(args, ("tests", "run", "--task", "--base", "origin/develop", "--budget", "600", "--fill"))
        self.assertEqual(kwargs["env"], {"ECHO_TESTS_NOT": "very-slow"})
        self.assertEqual(Path(kwargs["cwd"]), Path("slot12"))
        self.assertIn(("fetch", "-q", "origin", "develop"), self.gits)
        self.assertIn(("merge", "-q", "--ff-only", "origin/develop"), self.gits)  # a slot kept from an earlier try

    def test_the_budget_is_a_setting(self):
        self.flow.settings = lambda: {"budget_refresh": 90}
        self.answers = [(0, self.FILLER)]
        self.refresh.run_refresh(12)
        args = self.filler_run()[0]
        self.assertEqual((args[args.index("--base") + 1], args[args.index("--budget") + 1]),
                         ("origin/develop", "90"))

    def test_a_filler_timeout_line_keeps_the_full_test_id_with_spaces_and_quotes_it(self):
        self.answers = [(0, "filler at abc123: 1 ran, 1 to fix (never red)\n"
                          "  timeout: py:case one (its bound 2 s)\n")]
        self.refresh.run_refresh(12)
        (add,) = self.adds()
        self.assertEqual(add[1], "fix test py:case one")
        body = add[add.index("--body") + 1]
        self.assertIn("ran test py:case one at commit abc123", body)
        self.assertIn("run --id 'py:case one'", body)

    def test_each_failure_becomes_a_draft_fix_task_with_no_chain(self):
        self.answers = [(0, self.FILLER)]
        self.listed = [{"id": 50, "title": "fix test py:a.T.test_y: it is flaky", "status": "draft"}]
        self.refresh.run_refresh(12)
        (add,) = self.adds()
        self.assertEqual(add[1], "fix test py:a.T.test_x: it fails")
        self.assertEqual(add[add.index("--model-tag") + 1], "medium")
        self.assertEqual([add[i + 1] for i, w in enumerate(add) if w == "--label"], ["tests"])  # no chain label
        body = add[add.index("--body") + 1]
        self.assertIn("The filler of the tests refresh (task #12)", body)
        self.assertIn("at commit abc123", body)
        (again,) = [c for c in self.calls if c[:3] == ("section", "50", "seen again")]
        self.assertTrue(again[3].startswith("tests refresh (task #12) at commit abc123: flaky: py:a.T.test_y"))
        (result,) = [c for c in self.calls if c[:3] == ("section", "12", "result")]
        self.assertEqual(result[3].splitlines()[0], "filler at abc123: 2 to fix")
        self.assertIn("failed: py:a.T.test_x: draft task #101", result[3])

    def test_its_runs_go_to_dev_without_decay_then_the_slot_and_branch_go(self):
        self.answers = [(0, self.FILLER)]
        self.refresh.run_refresh(12)
        self.assertIn(("tests", "merged", "refresh/12", "--into", "develop", "--no-decay"), [a for a, k in self.runs])
        release = next(r for r in self.runs if r[0][:2] == ("slots", "release"))
        self.assertEqual(release[0], ("slots", "release", "--force"))
        self.assertIn(("branch", "-D", "refresh/12"), self.gits)
        self.assertEqual(self.moves(), [("move", "12", "done")])

    def test_the_branch_stays_when_a_folder_still_holds_it(self):
        self.answers = [(0, self.FILLER)]
        self.flow.worktree_of = lambda branch: Path("slot12")
        self.refresh.run_refresh(12)
        self.assertNotIn(("branch", "-D", "refresh/12"), self.gits)

    def test_a_failing_actuality_merge_blocks_and_keeps_the_branch_and_the_slot(self):
        self.answers = [(0, self.FILLER), (2, "unrecognized arguments: --no-decay")]  # a tests unit without it
        self.refresh.run_refresh(12)
        (move,) = self.moves()
        self.assertEqual(move[:3], ("move", "12", "blocked"))
        (merged,) = [c for c in self.calls if c[:3] == ("section", "12", "merged")]
        self.assertIn("unrecognized arguments: --no-decay", merged[3])
        self.assertEqual([r for r in self.runs if r[0][:2] == ("slots", "release")], [])  # the runs are on the branch
        self.assertNotIn(("branch", "-D", "refresh/12"), self.gits)
        self.assertEqual([c for c in self.calls if c[:3] == ("section", "12", "result")], [])

    def test_the_merge_tried_again_does_not_run_the_filler_again(self):
        self.answers = [(0, self.FILLER), (2, "boom")]
        self.refresh.run_refresh(12)  # the merge fails: blocked
        self.assertIn(("field", "12", "ran", "true"), self.calls)
        self.task["fields"]["ran"] = True  # a person fixed the cause, the task runs again
        self.runs.clear()
        self.calls.clear()
        self.answers = [(0, "")]
        self.refresh.run_refresh(12)
        self.assertEqual([r[0][:2] for r in self.runs if r[0][:2] == ("tests", "run")], [])
        self.assertEqual(self.adds(), [])  # the fix tasks were made once
        (result,) = [c for c in self.calls if c[:3] == ("section", "12", "result")]
        self.assertEqual(result[3].splitlines()[0], "filler at abc123: 2 to fix")
        self.assertEqual(self.moves(), [("move", "12", "done")])

    def test_a_filler_that_did_not_run_blocks_the_task_and_hands_nothing_in(self):
        self.answers = [(2, "usage: tests run ... unrecognized arguments: --fill")]
        self.refresh.run_refresh(12)
        (section,) = [c for c in self.calls if c[:3] == ("section", "12", "filler")]
        self.assertIn("The filler did not run (exit code 2). Its output", section[3])
        (move,) = self.moves()
        self.assertEqual(move[:3], ("move", "12", "blocked"))
        self.assertEqual([r for r in self.runs if r[0][:2] in (("tests", "merged"), ("slots", "release"))], [])
        self.assertEqual(self.adds(), [])

    def test_nothing_to_fix_is_a_result_too(self):
        self.answers = [(0, "filler at abc123: 3 ran, all passed (never red)\n")]
        self.refresh.run_refresh(12)
        (result,) = [c for c in self.calls if c[:3] == ("section", "12", "result")]
        self.assertEqual(result[3], "filler at abc123: nothing to fix")
        self.assertEqual(self.moves(), [("move", "12", "done")])

    def test_a_slot_that_cannot_fast_forward_blocks_the_task_and_is_kept(self):
        self.git_fails = "merge"  # a kept slot that diverged from dev
        self.answers = [(0, self.FILLER)]
        self.flow.run_as_agent(12, {"tests-refresh": self.refresh.run_refresh})
        (move,) = self.moves()
        self.assertEqual(move[:3], ("move", "12", "blocked"))
        self.assertIn("fast-forward", move[4])
        self.assertEqual([r for r in self.runs if r[0][:2] in (("tests", "run"), ("slots", "release"))], [])
        self.assertNotIn(("branch", "-D", "refresh/12"), self.gits)

    def test_the_event_is_a_command_too(self):
        got = []
        cli = module("matt-flow.cli")
        with mock.patch.object(cli.flow, "merged_dev", lambda *a: got.append(a) or {"refresh": "refresh: the cause"}), \
                mock.patch.object(cli.flow, "bind", lambda api: None), \
                mock.patch.object(sys, "stderr", io.StringIO()) as err:
            self.assertEqual(cli.merged_dev_(None, ["chain/login", "m1"]), 1)
        self.assertEqual(got, [("chain/login", "m1")])
        self.assertIn("refresh: the cause", err.getvalue())


class PlanModelTests(TestCase):
    """Planning validates every task before making drafts, independently of machine availability."""

    tags = ("cpu-low", "disk-low")

    def setUp(self):
        self.p = self.project(units=["matt-flow"])

    def echo(self, *args) -> subprocess.CompletedProcess:
        return self.p.run(*args)

    def plan(self, **over) -> subprocess.CompletedProcess:
        body = {"name": "p", "unit": "one result", "tasks": [{"key": "a", "title": "A", "model_tag": "low", "body": "x"}]}
        body.update(over)
        self.p.write("plan.json", json.dumps(body))
        return self.echo("matt-flow", "plan", "plan.json")

    def tasks(self) -> list[dict]:
        return json.loads(self.echo("tasks", "list", "--json").stdout)

    def refused(self, r, *words):
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        for w in words:
            self.assertIn(w, r.stderr)
        self.assertEqual(self.tasks(), [])  # nothing half made

    def test_a_plan_without_a_unit_is_refused(self):
        self.refused(self.plan(unit=""), "unit")
        self.refused(self.plan(unit=None), "unit")

    def test_missing_and_malformed_tags_are_refused_before_any_draft(self):
        for bad in ({}, {"agent_tags": ["local"]}, {"agent_tags": "x"}, {"model_tag": ""}, {"agent_tags": [" "]},
                    {"model_tag": 1}, {"agent_tags": [None]}):
            self.refused(self.plan(tasks=[{"key": "a", "title": "A", "model_tag": "custom"},
                                          {"key": "b", "title": "B", **bad}]), "task 'b'")

    def test_a_task_s_given_tests_are_its_field(self):
        r = self.plan(tasks=[{"key": "a", "title": "A", "model_tag": "low", "tests": ["fake:b1", "fake:b2"]}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        work = next(t for t in self.tasks() if t["type"] == "work")
        self.assertEqual(work["fields"]["repair_tests"], ["fake:b1", "fake:b2"])

    def test_old_fields_are_refused_even_with_a_model_tag(self):
        for key in ("tier", "agent", "model", "effort", "fallback"):
            self.refused(self.plan(tasks=[{"key": "a", "title": "A", "model_tag": "low", key: "x"}]), "removed")

    def test_old_tier_plan_names_the_new_fields_before_creating_drafts(self):
        result = self.plan(tasks=[{"key": "a", "title": "A", "model_tag": "low"},
                                  {"key": "b", "title": "B", "tier": "senior"}])
        self.refused(result, "task 'b'", "tier", "agent_tags", "model_tag")

    def test_owner_check_uses_both_tags_from_its_own_type(self):
        reviewer = {"agent_tags": ["private", "audit"], "model_tag": "independent"}
        self.p.local({"requires": {"tasks": ">=2"},
                      "configure": {"tasks": {"type_tags": {"owner-check": reviewer}}}})
        result = self.plan(tasks=[{"key": "a", "title": "A", "model_tag": "high", "agent_tags": ["work"]}])
        self.assertEqual(result.returncode, 0, result.stderr)
        tasks = {t["type"]: t["fields"] for t in self.tasks()}
        self.assertEqual({key: tasks["owner-check"][key] for key in reviewer}, reviewer)
        self.assertEqual(tasks["work"]["agent_tags"], ["work"])
        self.assertEqual(tasks["work"]["model_tag"], "high")

    def test_custom_model_and_agent_tags_apply_to_work_only(self):
        r = self.plan(tasks=[{"key": "a", "title": "A", "model_tag": "bespoke", "agent_tags": ["a", "b"]}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        drafts = self.tasks()
        self.assertEqual(next(t["title"] for t in drafts if t["type"] == "chain-end"), "Finish: p")
        tasks = {t["type"]: t["fields"] for t in drafts}
        self.assertEqual(tasks["work"]["agent_tags"], ["a", "b"])
        self.assertEqual(tasks["work"]["model_tag"], "bespoke")
        self.assertEqual(tasks["owner-check"]["model_tag"], "review")
        self.assertEqual(tasks["owner-check"]["agent_tags"], [])

    def test_the_unit_is_in_each_work_task(self):
        r = self.plan(unit="one result, one check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        work = next(t for t in self.tasks() if t["type"] == "work")
        self.assertEqual([s["text"] for s in self.show(work["id"])["sections"] if s["name"] == "unit"],
                         ["one result, one check"])

    def test_a_large_body_and_tests_field_travel_in_files(self):
        ids = [f"fake:long_{i}_" + "x" * 50 for i in range(300)]
        body = "\n".join(f"- {t}: a long line of context " + "y" * 40 for t in ids)
        r = self.plan(tasks=[{"key": "a", "title": "A", "model_tag": "low", "body": body, "tests": ids}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        work = next(t for t in self.tasks() if t["type"] == "work")
        self.assertEqual(work["fields"]["repair_tests"], ids)
        self.assertEqual(next(s["text"] for s in self.show(work["id"])["sections"] if s["name"] == "description"),
                         body)

    def show(self, tid) -> dict:
        return json.loads(self.echo("tasks", "show", str(tid), "--json").stdout)


class PlanExclusiveTests(TestCase):
    """`matt-flow plan`'s exclusion keys: the plan's on the chain, a task's on its work, owner check and tests; bad keys
    are refused before any draft is made."""

    def setUp(self):
        self.p = self.project(units=["matt-flow"])

    def echo(self, *args, env=None) -> subprocess.CompletedProcess:
        return self.p.run(*args, env=env)

    def plan(self, env=None, **over) -> subprocess.CompletedProcess:
        body = {"name": "p", "unit": "u", "tasks": [{"key": "a", "title": "A", "model_tag": "low"}]}
        body.update(over)
        self.p.write("plan.json", json.dumps(body))
        return self.echo("matt-flow", "plan", "plan.json", env=env)

    def tasks(self) -> list[dict]:
        return json.loads(self.echo("tasks", "list", "--json").stdout)

    def show(self, tid) -> dict:
        return json.loads(self.echo("tasks", "show", str(tid), "--json").stdout)

    @tags("cpu-low", "disk-low")
    def test_plan_and_task_keys_are_made_into_the_chain_and_its_tasks(self):
        r = self.plan(exclusive=["db", "deploy"], tasks=[
            {"key": "a", "title": "A", "model_tag": "low", "exclusive": ["schema", "seed"]},
            {"key": "b", "title": "B", "model_tag": "low", "after": ["a"], "exclusive": "schema"}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        made = json.loads(r.stdout)
        drafts = {t["id"]: t for t in self.tasks()}
        for key, keys in (("a", ["schema", "seed"]), ("b", ["schema"])):
            for part in ("work", "check", "tests"):
                self.assertEqual(drafts[made["tasks"][key][part]]["fields"].get("exclusive"), keys, (key, part))
        for key in ("end", "merge", "post_merge", "land"):
            self.assertNotIn("exclusive", drafts[made[key]]["fields"])  # the plan's keys are the chain's, no field
        chain = json.loads(self.echo("tasks", "chain", str(made["land"]), "exclusive", "--json").stdout)
        self.assertEqual(chain["keys"], ["db", "deploy"])
        r = self.echo("tasks", "release", str(made["land"]))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.show(made["tasks"]["a"]["work"])["exclusive"]["keys"],
                         ["db", "deploy", "schema", "seed"])
        self.assertEqual(self.show(made["tasks"]["b"]["work"])["exclusive"]["keys"], ["db", "deploy", "schema"])
        self.assertEqual(self.show(made["land"])["exclusive"]["keys"], ["db", "deploy", "dev"])

    @tags("cpu-low", "disk-low")
    def test_a_single_key_on_the_plan_is_the_chain_s(self):
        r = self.plan(exclusive="deploy")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        made = json.loads(r.stdout)
        chain = json.loads(self.echo("tasks", "chain", str(made["land"]), "exclusive", "--json").stdout)
        self.assertEqual(chain["keys"], ["deploy"])

    @tags("cpu-low", "disk-low")
    def test_a_bad_key_is_refused_before_any_draft(self):
        for word in ("two words", "a,b"):
            r = self.plan(exclusive=word)
            self.assertEqual((r.returncode, r.stdout), (1, ""))
            self.assertIn("plan", r.stderr)
            self.assertIn("exclusive", r.stderr)
            self.assertIn("no spaces or commas", r.stderr)
            r = self.plan(tasks=[{"key": "a", "title": "A", "model_tag": "low", "exclusive": word}])
            self.assertEqual((r.returncode, r.stdout), (1, ""))
            self.assertIn("task 'a'", r.stderr)
            self.assertIn("exclusive", r.stderr)
            self.assertIn("no spaces or commas", r.stderr)
            self.assertEqual(self.tasks(), [])  # nothing half made

    @tags("cpu-low", "disk-low")
    def test_a_key_with_an_embedded_nul_is_refused_before_any_draft(self):
        for bad in ("db\u0000key", ["db", "a\u0000b"]):
            r = self.plan(exclusive=bad)
            self.assertEqual((r.returncode, r.stdout), (1, ""))
            self.assertIn("plan", r.stderr)
            self.assertIn("exclusive", r.stderr)
            self.assertIn("NUL", r.stderr)
            r = self.plan(tasks=[{"key": "a", "title": "A", "model_tag": "low", "exclusive": bad}])
            self.assertEqual((r.returncode, r.stdout), (1, ""))
            self.assertIn("task 'a'", r.stderr)
            self.assertIn("exclusive", r.stderr)
            self.assertIn("NUL", r.stderr)
            self.assertEqual(self.tasks(), [])  # refused before any draft

    @tags("cpu-low", "disk-low")
    def test_keys_starting_with_a_dash_are_keys_not_options(self):
        r = self.plan(exclusive=["db", "--remove", "-device"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        made = json.loads(r.stdout)
        chain = json.loads(self.echo("tasks", "chain", str(made["land"]), "exclusive", "--json").stdout)
        self.assertEqual(chain["keys"], ["--remove", "-device", "db"])
        r = self.echo("tasks", "release", str(made["land"]))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.show(made["land"])["exclusive"]["keys"], ["--remove", "-device", "db", "dev"])

    @tags("cpu-low", "disk-low")
    def test_plan_keys_are_refused_from_a_task_run_while_task_keys_are_allowed(self):
        scoped = {"ECHO_TASK_SCOPE": "1"}
        r = self.plan(env=scoped, exclusive="db")
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("exclusion keys", r.stderr)
        self.assertIn("task run", r.stderr)
        self.assertEqual(self.tasks(), [])  # refused before any draft
        r = self.plan(env=scoped, tasks=[
            {"key": "a", "title": "A", "model_tag": "low", "exclusive": ["schema"]}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        made = json.loads(r.stdout)
        drafts = {t["id"]: t for t in self.tasks()}
        for part in ("work", "check", "tests"):
            self.assertEqual(drafts[made["tasks"]["a"][part]]["fields"].get("exclusive"), ["schema"])


class OwnerCheckTests(TestCase):
    def setUp(self):
        self.flow = load_flow()

    def test_the_owner_check_reviews_the_task_and_its_effect_on_the_system_and_not_the_unit(self):
        work = {"id": 1, "title": "W", "fields": {"chain": "chain/x", "slot": "s"},
                "sections": [{"name": "unit", "text": "ONE-UNIT-TEXT"}]}
        text = self.flow.check_input({"id": 2, "fields": {}}, work)
        self.assertIn("Review the task and how it affects the rest of the system. Every real bug is CHANGES", text)
        self.assertIn("a bug the task causes elsewhere", text)
        self.assertIn("Do not write at all: hypotheticals", text)
        self.assertNotIn("Later", text)
        self.assertNotIn("every side", text)
        self.assertNotIn("ONE-UNIT-TEXT", text)
        self.assertNotIn("unit", text)


class WorkInputTests(TestCase):
    def setUp(self):
        self.flow = load_flow()
        self.flow.tests_info = lambda: TESTS

    def test_the_worker_is_told_to_work_as_a_mature_developer_and_nothing_of_test_speed(self):
        text = self.flow.work_input({"id": 1, "title": "W", "sections": []}, Path("s"), "task/1", "chain/x", "")
        self.assertIn("Work as a strong, mature developer", text)
        self.assertIn("understand the problem first, then solve its cause", text)
        self.assertIn("`python _echo/client/echo.py tests lint`", text)
        for gone in ("speed", "slow", "1.5s", "minutes"):
            self.assertNotIn(gone, text)


class FindingsModelTests(TestCase):
    def test_findings_use_the_client_reply_without_tools(self):
        flow = load_flow()
        flow.settings = lambda: {"findings_agent_tags": ["private"], "findings_model_tag": "text"}
        flow.tasks = mock.Mock()
        with mock.patch.object(module("agents.client"), "call", return_value={"outcome": "done", "reply": "ok"}) as call:
            text = flow.select_findings({"id": 1, "title": "next", "sections": []}, ["note"])
        self.assertEqual(text, "ok")
        config = call.call_args.args[0]
        self.assertEqual((config["agent_tags"], config["model_tag"], config["tools"]), (["private"], "text", False))


class ReleaseTests(TestCase):
    """release's prepare and finish on stand-ins: one at a time, only in a slot; the bump is checked before the tests;
    the unmeasured tests, every test but very-slow, then the `staging` ones, in one budget; over it the agent makes them
    faster (every round: no limit); too-slow only too; red goes back (5 rounds); an empty gate never passes; green goes
    to staging; dev
    moving keeps coming in; a rerun after a block goes straight to the staging step. The release works on its own
    branch release/<id>; a blocked one holds the next; a merge-dev and a release's gate exclude each other."""

    GREEN = "3 passed or skipped, 0 failed or not run"

    def setUp(self):
        self.flow = f = load_flow()
        self.calls, self.runs, self.versions, self.staged, self.answers, self.other = [], [], [], [], [], []
        self.root = self.temp_root().resolve() / "repo"
        self.slot = str(self.root.parent / "repo.slots" / "1")
        self.task = {"id": 5, "type": "release", "status": "done", "deps": [], "sections": [],
                     "fields": {"slot": self.slot, "model_tag": "high"}}
        self.others, self.version_code, self.conflicts, self.pushed = [], 0, [], [True]
        self.branch, self.listed, self.head, self.settings = "release/5", ["[1, 2, 3]"], "h1", {}
        self.unmeasured = "[]"  # `tests list --unmeasured`: the tests this clone never ran
        f.tasks = self.tasks
        f.settings = lambda: self.settings
        f.deep = lambda: True  # test_deep_performance on: tiers in one budget
        f.root = lambda: self.root
        f.dev_branch = lambda: "develop"
        f.staging_branch = lambda: "main"
        f.tests_info = lambda: TESTS
        f.has_origin = lambda cwd: False
        f.uncommitted = lambda task, cwd: True
        f.echo = self.echo
        f.version_cmd = self.version_cmd
        f.release_dev = lambda cwd, dev: self.conflicts.pop(0) if self.conflicts else []
        f.push_dev = lambda cwd, dev: self.pushed.pop(0) if len(self.pushed) > 1 else self.pushed[0]
        f.to_staging = lambda task, cwd, dev, commit: self.staged.append((dev, commit))
        f.slot_for = lambda *a: self.calls.append(("slot_for", *a)) or Path(self.slot)
        f.git = self.git

    def git(self, *a, **k):
        if a[:2] == ("branch", "--show-current"):
            return self.branch
        if a[:2] == ("rev-parse", "HEAD"):
            return self.head
        return ""

    def tasks(self, *a):
        self.calls.append(a)
        if a[0] == "show":
            return self.task
        if a[0] == "list":
            return [t for t in self.others if t.get("type", "release") == a[2]]
        return None

    def echo(self, *a, **k):
        if a[:2] == ("tests", "list"):
            listed = (self.unmeasured if "--unmeasured" in a else
                      self.listed.pop(0) if len(self.listed) > 1 else self.listed[0])
            return types.SimpleNamespace(returncode=0, stdout=listed, stderr="")
        if a[:2] != ("tests", "run"):
            self.other.append(a)
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        self.runs.append((a, k))
        code, out = self.answers.pop(0) if self.answers else (0, self.GREEN)
        return types.SimpleNamespace(returncode=code, stdout=out, stderr="")

    def version_cmd(self, where, *args):
        self.versions.append(args)
        return types.SimpleNamespace(returncode=self.version_code, stdout="", stderr="semver needs a bump")

    def finish(self):
        self.flow.finish_release({"task": {"id": 5}})

    def moves(self) -> list:
        """Every move of this task by its first three items: a send-back is one repeat, never a block."""
        return [c[:3] for c in self.calls if c[:1] == ("move",) and c[1] == "5"]

    def sent_back(self, name="tests") -> str:
        (section,) = [c for c in self.calls if c[:3] == ("section", "5", name)]
        self.assertEqual(self.moves(), [("move", "5", "repeat")])
        return section[3]

    def blocked(self) -> str:
        (move,) = [c for c in self.calls if c[:3] == ("move", "5", "blocked")]
        return move[4]

    def test_the_unmeasured_then_every_test_but_very_slow_then_the_staging_ones_in_one_budget(self):
        self.finish()
        (first, k1), (second, k2), (third, k3) = self.runs
        self.assertEqual(first, ("tests", "run", "--unmeasured", "--budget", "1800"))  # no settings: 30 minutes
        self.assertEqual(second[:4], ("tests", "run", "--not", "very-slow"))
        self.assertEqual(third[:4], ("tests", "run", "--tag", "staging"))  # any speed: very-slow too
        self.assertLessEqual(float(third[third.index("--budget") + 1]), 1800)
        self.assertEqual((k1["env"], k2["env"], k3["env"]), ({}, {}, {}))  # no speed left out, no --task base
        self.assertEqual(self.staged, [("develop", "h1")])
        self.assertIn(("field", "5", "tested", '"h1"'), self.calls)  # a rerun goes straight to the staging step
        self.assertIn(("tests", "merged", "release/5", "--into", "develop"), self.other)  # its runs count for dev
        (gate,) = [c for c in self.calls if c[:3] == ("section", "5", "gate")]
        self.assertIn("9 test(s) ran", gate[3])

    def test_deep_performance_off_runs_every_test_in_one_run_with_no_budget(self):
        self.flow.deep = lambda: False
        self.finish()
        ((run, kw),) = self.runs
        self.assertEqual(run, ("tests", "run"))  # no speed left out, no --budget: test_timeout bounds each test
        self.assertEqual(kw["env"], {})
        self.assertEqual(self.staged, [("develop", "h1")])

    def test_the_bump_is_checked_before_the_tests(self):
        self.task["fields"]["bump"] = "minor"
        self.version_code = 1
        self.finish()
        self.assertEqual(self.versions, [("next", "--bump", "minor")])
        self.assertIn("semver needs a bump", self.sent_back("version"))
        self.assertEqual((self.runs, self.staged), ([], []))

    def test_nothing_to_release_still_runs_the_tests(self):
        self.version_code = 3
        self.finish()
        self.assertEqual((len(self.runs), len(self.staged)), (3, 1))

    def test_over_the_budget_the_agent_makes_the_tests_faster(self):
        self.answers = [(3, "killed at 1800s")]
        self.finish()
        self.assertEqual(len(self.runs), 1)  # the others do not run after a kill
        text = self.sent_back()
        self.assertIn("faster in this folder", text)
        self.assertIn("can be load", text)
        self.assertNotIn("round", text)  # the agent is not told of rounds
        self.assertEqual(self.staged, [])

    def test_over_the_budget_names_the_never_measured_without_a_counter_or_a_promise(self):
        """The count is taken before the run: a kill can leave some of those tests unmeasured, so the note says
        only how many had never run and what they may have cost, never that they are measured or what runs next.
        The raw output may itself say round."""
        self.unmeasured = "[1, 2]"  # two tests this clone had never run
        self.answers = [(3, "killed: round 2 of 3 of the runner\nfailed: py:a.T.test_roundtrip")]
        self.finish()
        instructions, _, raw = self.sent_back().partition("What ran before the kill:")
        self.assertIn("2 test(s) had never run in this clone", instructions)
        self.assertIn("may have filled the budget", instructions)
        self.assertNotRegex(instructions, r"round \d+ of")  # no counter of a test run
        self.assertNotIn("measured now", instructions)  # a kill can leave them unmeasured
        self.assertNotIn("next round", instructions)
        self.assertNotIn("tests run again", instructions)
        self.assertNotIn("runs it again", instructions)
        self.assertIn("round 2 of 3", raw)  # the raw output is left as it came
        self.assertEqual(self.staged, [])

    def test_over_the_budget_a_fourth_and_a_fifth_time_are_still_sent_back(self):
        for rounds in (2, 3, 4):  # over the budget the 3rd time (the old cutoff), 4th, 5th
            self.calls.clear()
            self.task["fields"]["over_rounds"] = rounds  # what an older flow counted
            self.answers = [(3, "killed")]
            self.finish()
            text = self.sent_back()  # one repeat, never blocked
            self.assertIn("faster in this folder", text)
            self.assertNotIn("round ", text)  # no round counter in what the agent reads
            self.assertNotIn("measured now", text)  # no promise that the unmeasured ones ran
            self.assertNotIn("next round", text)
            self.assertEqual([c for c in self.calls if c[0] == "field"], [])  # no retired or red round counted
            self.assertEqual(self.staged, [])

    def test_too_slow_only_a_fourth_time_is_still_sent_back(self):
        for rounds in (2, 3):  # too-slow only the 3rd time (the old cutoff) and the 4th
            self.calls.clear()
            self.task["fields"]["slow_rounds"] = rounds  # what an older flow counted
            self.answers = [(1, ChainEndTests.SLOW), (1, "too-slow: py:a.T.test_z (6.0s > 5s x1 = 5.0s)\n")]
            self.finish()
            text = self.sent_back()  # one repeat, never blocked
            self.assertIn("too-slow, also when run again alone", text)
            self.assertNotIn("round ", text)  # no round counter in what the agent reads
            self.assertNotIn("tests run again", text)  # no promise of what the system does next
            self.assertNotIn("runs it again", text)
            self.assertEqual([c for c in self.calls if c[0] == "field"], [])  # no retired or red round counted

    def test_the_budget_running_out_while_too_slow_ones_run_alone_is_over_it(self):
        self.settings = {"budget_release": 1}
        self.answers = [(1, ChainEndTests.SLOW)]
        self.finish()
        self.assertEqual(len(self.runs), 1)  # less than RERUN_FLOOR left: nothing runs alone
        text = self.sent_back()
        self.assertIn("faster in this folder", text)
        self.assertNotIn("round", text)  # the agent is not told of rounds
        self.assertEqual([c for c in self.calls if c[0] == "field"], [])  # no retired or red round counted

    def test_alone_cut_at_the_end_of_the_budget_is_over_it(self):
        self.flow.suite = lambda *a, **k: (self.flow.OVER, "killed")
        rc, out, slow_only = self.flow.alone(Path(self.slot), "", 1, ChainEndTests.SLOW, self.flow.Clean(600),
                                             never=(), budget_is_over=True)
        self.assertEqual((rc, slow_only), (self.flow.OVER, False))
        self.assertIn("cut at the end of the budget", out)

    def test_red_goes_back_five_times_then_blocks(self):
        self.answers = [(1, "FAIL: test_x\n1 passed or skipped, 1 failed or not run")]
        self.finish()
        self.assertIn("FAIL: test_x", self.sent_back())
        self.assertNotIn("round ", self.sent_back())  # no round counter in what the agent reads
        self.assertEqual((self.staged, self.versions), ([], [("next",)]))  # no merge into staging, no version
        self.calls.clear()
        self.task["fields"]["test_rounds"] = 4
        self.answers = [(1, "FAIL: test_x\n1 passed or skipped, 1 failed or not run")]
        self.finish()
        self.assertIn("failed 5 times", self.blocked())

    def test_too_slow_only_runs_again_alone_with_no_speed_left_out(self):
        self.answers = [(1, ChainEndTests.SLOW), (0, "1 passed")]
        self.finish()
        (alone, kwargs) = self.runs[1]
        self.assertEqual(alone[:4], ("tests", "run", "--id", "py:a.T.test_z"))
        self.assertEqual(kwargs["env"], {})  # a slow test is run alone too
        self.assertEqual(len(self.staged), 1)

    def test_no_tests_unit_is_never_green(self):
        self.flow.tests_info = lambda: None
        self.finish()
        self.assertIn("no test adapter", self.blocked())
        self.assertEqual((self.runs, self.staged), ([], []))

    def test_a_gate_that_ran_no_test_is_never_green(self):
        self.answers = [(0, "0 passed or skipped, 0 failed or not run")] * 3
        self.finish()
        self.assertIn("ran no test", self.blocked())
        self.assertEqual(self.staged, [])

    def test_a_test_left_unmeasured_is_never_green(self):
        self.answers = [(0, self.GREEN), (0, "1 unmeasured test(s) not selected (very-slow until ...)\n" + self.GREEN)]
        self.finish()
        self.assertIn("unmeasured", self.blocked())
        self.assertEqual(self.staged, [])

    def test_fewer_tests_than_at_the_start_blocks_and_the_commits_are_written_down(self):
        self.task["fields"].update(test_count=5, start="h0")
        self.finish()
        self.assertIn("5 tests at the start of the release, 3 now", self.blocked())
        self.assertTrue([c for c in self.calls if c[:3] == ("section", "5", "commits")])
        self.assertEqual(self.staged, [])

    def test_dev_moving_with_conflicts_goes_back(self):
        self.conflicts = [["a.py"]]
        self.finish()
        self.assertIn("a.py", self.sent_back("merge"))
        self.assertEqual(self.runs, [])

    def test_dev_moved_before_the_push_is_tested_again(self):
        self.pushed = [False, True]
        self.finish()
        self.assertEqual(len(self.runs), 6)
        self.assertEqual(len(self.staged), 1)

    def test_dev_that_keeps_moving_is_blocked(self):
        self.pushed = [False]
        self.finish()
        self.assertIn("moved on 3 times", self.blocked())
        self.assertEqual(self.staged, [])

    def test_released_once(self):
        self.task["fields"]["released"] = True
        self.finish()
        self.assertEqual((self.runs, self.versions), ([], []))

    def test_a_folder_not_on_its_branch_blocks(self):
        self.branch = "main"  # a block in the staging step left it there
        self.finish()
        self.assertIn("not release/5", self.blocked())
        self.assertEqual((self.runs, self.staged), ([], []))

    def test_a_rerun_with_the_tested_commit_goes_straight_to_the_staging_step(self):
        self.task["fields"]["tested"] = "h1"
        self.finish()
        self.assertEqual((self.runs, self.versions, self.staged), ([], [], [("develop", "h1")]))

    def test_a_tested_commit_the_folder_moved_from_blocks(self):
        self.task["fields"]["tested"] = "h0"
        self.finish()
        self.assertIn("moved from the tested commit", self.blocked())
        self.assertEqual(self.staged, [])

    def test_finish_release_by_hand_reopens_a_blocked_release_for_a_script_session(self):
        self.task["status"] = "blocked"
        self.flow.finish_release_again("5")
        self.assertIn(("field", "5", "retry", json.dumps({"why": "by hand", "wait": 0})), self.calls)
        self.assertIn(("move", "5", "open"), self.calls)
        self.task["fields"]["retry"] = {"why": "by hand", "wait": 0}
        out = self.flow.prepare_release({"task": self.task})
        self.assertEqual((out["agent_tags"], out["cwd"]), (["matt-flow"], self.slot))
        self.task["fields"]["released"] = True
        with self.assertRaises(self.flow.FlowError):
            self.flow.finish_release_again("5")
        self.task.update(type="work", fields={})
        with self.assertRaises(self.flow.FlowError):
            self.flow.finish_release_again("5")

    def test_prepare_takes_its_own_branch_from_dev_and_looks_at_no_other_task(self):
        # one at a time, apart from merges into dev: the keys `dev` and `staging` (MattFlowKeysTests), not its prepare
        self.others = [{"id": 4, "status": "blocked", "fields": {"slot": "x"}},
                       {"id": 7, "type": "merge-dev", "status": "work", "fields": {"slot": "x"}}]
        out = self.flow.prepare_release({"task": self.task})
        self.assertIn(("slot_for", "release5", "release/5", "develop"), self.calls)  # its own branch from dev
        self.assertEqual(out["cwd"], self.slot)
        self.assertIn("bump patch", out["input"])
        self.assertIn("the release notes or changelog", out["input"])
        self.assertNotIn("migrations", out["input"])
        self.assertIn(("field", "5", "start", '"h1"'), self.calls)
        self.assertIn(("field", "5", "test_count", "3"), self.calls)
        self.assertNotIn("list", [c[0] for c in self.calls])

    def test_tests_dev_removed_meanwhile_do_not_count_against_the_release(self):
        self.task["fields"].update(test_count=5, start="h0")
        self.listed = ["[1, 2, 3, 4, 5]", "[1, 2, 3]"]  # before and after dev came in: a teammate removed two

        def bring(cwd, dev):
            self.head = "h2"
            return []
        self.flow.release_dev = bring
        self.finish()
        self.assertIn(("field", "5", "test_count", "3"), self.calls)
        self.assertNotIn("move", [c[0] for c in self.calls])
        self.assertEqual(len(self.staged), 1)

    def test_back_merges_dev_that_moved_and_pushes_again(self):
        self.flow.contains = lambda cwd, ref: True
        self.pushed = [False, True]
        self.flow.back(self.task, Path(self.slot), "develop", "main", "h2")
        self.assertEqual(self.pushed, [True])
        self.assertFalse([c for c in self.calls if c[:3] == ("section", "5", "back")])

    def test_back_written_down_when_dev_keeps_moving(self):
        self.flow.contains = lambda cwd, ref: True
        self.pushed = [False]
        self.flow.back(self.task, Path(self.slot), "develop", "main", "h2")
        (back,) = [c for c in self.calls if c[:3] == ("section", "5", "back")]
        self.assertIn("kept moving", back[3])


class ReleaseGitTests(TestCase):
    """release's staging step in real folders: the tested dev commit is merged into the staging branch where git
    allows it (the folder holding it, else the slot), the version made there, staging merged back into dev. The slot
    holds the release's branch release/5 made from dev; without origin dev is the local branch."""

    def setUp(self):
        tmp = self.temp_root().resolve()
        self.main = main = tmp / "main"
        self.slot = tmp / "slot"
        main.mkdir()
        git(main, "init", "-q", "-b", "main")
        with open(main / ".git/config", "a", encoding="utf-8") as cfg:  # as three `git config` calls, no processes
            cfg.write("[user]\n\temail = t@t\n\tname = t\n[core]\n\tautocrlf = false\n")
        self.commit(main, "a.txt", "one\n")
        git(main, "branch", "dev")
        git(main, "worktree", "add", "-q", "-b", "release/5", str(self.slot), "dev")
        self.commit(self.slot, "dev.txt", "dev\n")
        self.flow = f = load_flow()
        self.calls, self.made, self.make_code, self.keys, self.fail_publish = [], [], 0, {}, False
        self.tag_with = ()  # `git tag`'s options
        self.task = {"id": 5, "fields": {"slot": str(self.slot)}, "sections": []}
        f.tasks = lambda *a: self.calls.append(a)
        f.root = lambda: main
        f.dev_branch = lambda: "dev"
        f.staging_branch = lambda: "main"
        f.echo = lambda *a, **k: self.calls.append(("echo", *a))
        f.version_cmd = self.version_make

    def commit(self, where, name, text):
        (where / name).write_text(text, encoding="utf-8")
        git(where, "add", "-A")
        git(where, "commit", "-q", "-m", name)

    def version_make(self, where, *args):
        """versions' commands: `make` as echo's own new-version does it, a commit on the staging branch, and what
        `make --key` made answered by `made`. The calls but `made` are kept in self.made, without the key."""
        if args[0] == "made":
            found = self.keys.pop(args[1], None) if "--forget" in args else self.keys.get(args[1])
            said = json.dumps(dict(zip(("version", "commit", "tag"), found))) if found else ""
            return types.SimpleNamespace(returncode=0 if found or "--forget" in args else 3, stdout=said, stderr="")
        key = args[args.index("--key") + 1] if "--key" in args else None
        self.made.append((where, args[:args.index("--key")] if key else args))
        code, out, err = self.make_code, "", "nothing to release" if self.make_code else ""
        if args[0] == "make" and not code:
            tagged = git(where, "tag", "--points-at", "HEAD").split()
            if tagged:
                return types.SimpleNamespace(returncode=1, stdout="", stderr=f"HEAD is already {tagged[0]}")
            version = f"1.{sum(a[0] == 'make' for _, a in self.made)}.0"
            self.commit(where, "VERSION", version + "\n")
            git(where, "tag", *self.tag_with, "v" + version)
            self.keys[key] = version, self.rev(where, "HEAD"), self.rev(where, f"refs/tags/v{version}")
            out = f"made {version}"
        if self.fail_publish and not code:
            code, err = 1, "v is made; versions:published failed:\nno network\nrun it again when fixed: `x`"
        return types.SimpleNamespace(returncode=code, stdout=out, stderr=err)

    def stage(self):
        self.flow.to_staging(self.task, self.slot, "dev", self.rev(self.slot, "HEAD"))

    def branch(self, where):
        return subprocess.run(["git", "-C", str(where), "branch", "--show-current"], capture_output=True,
                              text=True).stdout.strip()

    def rev(self, where, ref):
        return subprocess.run(["git", "-C", str(where), "rev-parse", ref], capture_output=True,
                              text=True).stdout.strip()

    def contains(self, where, ref, commit):
        return subprocess.run(["git", "-C", str(where), "merge-base", "--is-ancestor", commit, ref]).returncode == 0

    def test_in_the_folder_holding_staging_dev_goes_in_the_version_is_made_and_comes_back(self):
        tested = self.rev(self.slot, "HEAD")
        self.stage()
        self.assertEqual(self.made, [(self.main, ("make",))])
        self.assertTrue(self.contains(self.main, "main", tested))
        self.assertTrue(self.contains(self.main, "dev", self.rev(self.main, "main")))  # merged back
        self.assertEqual((self.main / "VERSION").read_text(encoding="utf-8"), "1.1.0\n")
        self.assertEqual(self.keys, {})  # released: nothing is left to take up
        self.assertIn(("field", "5", "released", "true"), self.calls)
        self.assertIn(("field", "5", "version", '"v1.1.0"'), self.calls)  # the tag's, not what core printed
        self.assertIn(("echo", "slots", "release", "--force"), self.calls)

    def test_the_bump_named_goes_to_version_make(self):
        self.task["fields"]["bump"] = "major"
        self.stage()
        self.assertEqual(self.made[0][1], ("make", "--bump", "major"))

    def test_with_no_folder_holding_staging_the_slot_does_it_and_returns_to_its_branch(self):
        git(self.main, "switch", "-q", "--detach")
        tested = self.rev(self.slot, "HEAD")
        self.stage()
        self.assertEqual(self.made[0][0], self.slot)
        self.assertTrue(self.contains(self.main, "main", tested))
        self.assertEqual(self.branch(self.slot), "release/5")
        self.assertTrue(self.contains(self.main, "dev", self.rev(self.main, "main")))

    def test_a_conflict_with_staging_is_aborted_and_blocks(self):
        self.commit(self.main, "dev.txt", "a hotfix on main\n")
        before = self.rev(self.main, "main")
        with self.assertRaises(self.flow.FlowError) as e:
            self.stage()
        self.assertIn("a person merges", str(e.exception))
        self.assertEqual(self.rev(self.main, "main"), before)
        self.assertFalse((self.main / ".git/MERGE_HEAD").exists())
        self.assertEqual(self.made, [])

    def test_a_dirty_folder_holding_staging_is_not_touched(self):
        (self.main / "a.txt").write_text("edited\n", encoding="utf-8")
        with self.assertRaises(self.flow.FlowError) as e:
            self.stage()
        self.assertIn("uncommitted changes", str(e.exception))
        self.assertEqual(self.made, [])

    def test_nothing_to_release_keeps_the_merge_and_makes_no_version(self):
        self.make_code = 3
        tested = self.rev(self.slot, "HEAD")
        self.stage()
        self.assertTrue(self.contains(self.main, "main", tested))
        (note,) = [c for c in self.calls if c[:3] == ("section", "5", "release")]
        self.assertIn("no version", note[3])
        self.assertNotIn("version", [c[2] for c in self.calls if c[0] == "field"])
        self.assertIn(("field", "5", "released", "true"), self.calls)
        self.assertEqual(self.made, [(self.main, ("make",))])  # nothing is published
        self.assertTrue(self.contains(self.main, "dev", self.rev(self.main, "main")))  # merged back
        self.assertEqual(git(self.main, "tag"), "")

    def test_a_failing_version_make_blocks_and_says_where_the_merge_is(self):
        self.make_code = 1
        with self.assertRaises(self.flow.FlowError) as e:
            self.stage()
        self.assertIn("`versions make` failed", str(e.exception))
        self.assertNotIn(("field", "5", "released", "true"), self.calls)

    def test_a_failure_in_the_slot_leaves_it_on_its_branch_with_no_merge_under_way(self):
        self.commit(self.main, "dev.txt", "a hotfix on main\n")
        git(self.main, "switch", "-q", "--detach")  # no folder holds main: the slot does the staging step
        with self.assertRaises(self.flow.FlowError):
            self.stage()  # dev.txt in conflict, in the slot
        self.assertEqual(self.branch(self.slot), "release/5")
        self.assertFalse(self.flow.merging(self.slot))

    def test_a_failing_version_make_in_the_slot_leaves_it_on_its_branch(self):
        git(self.main, "switch", "-q", "--detach")
        self.make_code = 1
        with self.assertRaises(self.flow.FlowError):
            self.stage()
        self.assertEqual(self.branch(self.slot), "release/5")

    def test_staging_not_in_dev_is_merged_in_first(self):
        self.commit(self.main, "hotfix.txt", "fix\n")
        fixed = self.rev(self.main, "main")
        self.flow.has_origin = lambda cwd: False
        self.assertEqual(self.flow.heal(self.slot, "dev", "main"), [])
        self.assertTrue(self.contains(self.slot, "HEAD", fixed))
        self.assertEqual(self.flow.heal(self.slot, "dev", "main"), [])  # nothing more to merge

    def test_without_origin_the_local_dev_moves_on_unless_it_moved_itself(self):
        head = self.rev(self.slot, "HEAD")
        self.assertTrue(self.flow.push_dev(self.slot, "dev"))
        self.assertEqual(self.rev(self.main, "dev"), head)
        git(self.main, "switch", "-q", "dev")  # dev in a person's checkout, and moved there
        self.commit(self.main, "other.txt", "x\n")
        self.commit(self.slot, "more.txt", "y\n")
        self.assertFalse(self.flow.push_dev(self.slot, "dev"))
        self.assertEqual(self.flow.release_dev(self.slot, "dev"), [])  # merged in, then it moves that folder on
        self.assertTrue(self.flow.push_dev(self.slot, "dev"))
        self.assertEqual(self.rev(self.main, "HEAD"), self.rev(self.slot, "HEAD"))
        self.assertTrue((self.main / "more.txt").exists())

    def test_the_release_s_branch_is_deleted_after_the_release(self):
        self.flow.echo = lambda *a, **k: git(self.slot, "switch", "-q", "--detach")  # slots release
        self.stage()
        self.assertEqual(subprocess.run(["git", "-C", str(self.main), "branch", "--list", "release/5"],
                                        capture_output=True, text=True).stdout.strip(), "")

    def commands(self) -> list[tuple]:
        return [args for _, args in self.made]

    def unpublished(self) -> str:
        """The staging step whose publishing fails: the version is made. -> its commit."""
        self.fail_publish = True
        with self.assertRaisesRegex(self.flow.FlowError, "(?s)^v1.1.0 is tagged at .*finish-release 5`.*no network$"):
            self.stage()
        self.fail_publish = False
        return self.rev(self.main, "v1.1.0^{commit}")

    def with_origin(self) -> Path:
        """An origin with main and dev as they are, and another clone of it."""
        self.origin, other = self.main.parent / "origin.git", self.main.parent / "other"
        git(self.main, "clone", "-q", "--bare", str(self.main), str(self.origin))
        git(self.main, "remote", "add", "origin", str(self.origin))
        git(self.slot, "push", "-q", "origin", "HEAD:dev")
        git(self.main, "clone", "-q", str(self.origin), str(other))
        with open(other / ".git/config", "a", encoding="utf-8") as cfg:
            cfg.write("[user]\n\temail = t@t\n\tname = t\n")
        return other

    def test_a_version_not_published_in_the_slot_is_published_again_there(self):
        git(self.main, "switch", "-q", "--detach")  # no folder holds main: the slot does the staging step
        made = self.unpublished()
        self.assertEqual(self.branch(self.slot), "release/5")
        self.stage()
        self.assertEqual(self.commands(), [("make",), ("publish", "1.1.0", made)])
        self.assertEqual(self.rev(self.main, "main"), made)
        self.assertTrue(self.contains(self.main, "dev", made))
        self.assertIn(("field", "5", "version", '"v1.1.0"'), self.calls)
        self.assertEqual(self.keys, {})

    def test_a_tag_the_release_s_key_did_not_make_is_never_taken_up(self):
        # a finish stopped before its tag, then a release by hand on the very commit; or another clone's tag that
        # `versions make` fetched: staging's head has a version, the key has none
        git(self.main, "merge", "-q", "--ff-only", "release/5")
        git(self.main, "tag", "v1.0.0")
        for _ in range(2):  # the finish again: the same answer
            with self.assertRaisesRegex(self.flow.FlowError, "HEAD is already v1.0.0"):
                self.stage()
        self.assertEqual(self.commands(), [("make",), ("make",)])

    def test_the_version_of_another_tested_commit_is_not_taken_up(self):
        self.unpublished()
        self.commit(self.slot, "more.txt", "x\n")  # the release's gate ran again on another commit
        self.stage()
        self.assertEqual(self.commands(), [("make",), ("make",)])
        self.assertIn(("field", "5", "version", '"v1.2.0"'), self.calls)

    def test_a_tag_deleted_here_comes_back_from_origin(self):
        self.with_origin()
        made = self.unpublished()
        git(self.main, "push", "-q", "origin", "main", "v1.1.0")
        git(self.main, "tag", "-d", "v1.1.0")
        self.stage()
        self.assertEqual(self.commands(), [("make",), ("publish", "1.1.0", made)])
        self.assertEqual(self.rev(self.main, "v1.1.0"), made)

    def test_a_commit_pushed_on_the_version_while_origin_is_read_goes_back_into_dev(self):
        other = self.with_origin()
        made, real = self.unpublished(), self.flow.git
        git(self.main, "push", "-q", "origin", "main", "v1.1.0")
        git(other, "pull", "-q", "origin", "main")
        self.commit(other, "theirs.txt", "x\n")

        def moving(*args, **kw):
            said = real(*args, **kw)
            if args[0] == "ls-remote":  # right after it: before the fetch
                git(other, "push", "-q", "origin", "HEAD:main")
            return said
        self.flow.git = moving
        self.stage()
        self.assertEqual(self.commands(), [("make",), ("publish", "1.1.0", made)])
        self.assertTrue(self.contains(self.origin, "dev", self.rev(other, "HEAD")))

    def blocked_with(self, said: str) -> list[str]:
        """The staging step blocks. -> the commands its reason gives."""
        with self.assertRaisesRegex(self.flow.FlowError, said) as e:
            self.stage()
        self.assertLessEqual(len(str(e.exception)), self.flow.REASON)
        return str(e.exception).split("`")[1::2]

    def test_another_tag_of_the_version_s_commit_is_never_pushed_or_published_for_it(self):
        self.with_origin()
        self.tag_with = ("-a", "-m", "signed")  # as a signed one: an object of its own
        made = self.unpublished()
        ours = self.rev(self.main, "v1.1.0")
        self.assertNotEqual(ours, made)
        git(self.main, "tag", "-f", "v1.1.0", made)
        (put_back, _) = self.blocked_with("v1.1.0 here is not the tag this release made")
        subprocess.run(put_back, shell=True, check=True, capture_output=True)
        self.assertEqual(self.rev(self.main, "v1.1.0"), ours)
        git(self.main, "push", "-q", "origin", "main", f"{made}:refs/tags/v1.1.0")  # another clone's
        self.blocked_with("origin has another tag v1.1.0 of that commit")
        git(self.main, "tag", "-d", "v1.1.0")  # nor is origin's taken when ours is gone here
        (drop, _) = self.blocked_with("origin has another tag v1.1.0 of that commit")
        self.assertEqual(self.commands(), [("make",)])
        subprocess.run(drop, shell=True, check=True, capture_output=True)
        self.stage()
        self.assertEqual(self.commands(), [("make",), ("publish", "1.1.0", made)])
        self.assertEqual((self.rev(self.origin, "v1.1.0"), self.rev(self.main, "v1.1.0")), (ours, ours))

    def another_commit_s_version(self, *then: str) -> None:
        """Origin has the name on another commit: the block's commands (and git `then`), and the next one is made."""
        other = self.with_origin()
        self.unpublished()
        self.commit(other, "theirs.txt", "x\n")
        git(other, "tag", "v1.1.0")
        git(other, "push", "-q", "origin", "HEAD:main", "v1.1.0")
        for command in self.blocked_with("origin has another v1.1.0")[:-1]:
            subprocess.run(command, shell=True, check=True, capture_output=True)
        if then:
            git(self.main, *then)
        self.stage()
        self.assertEqual(self.commands(), [("make",), ("make",)])
        self.assertIn(("field", "5", "version", '"v1.2.0"'), self.calls)

    def test_origin_s_version_of_another_commit_keeps_the_name_and_the_next_one_is_made(self):
        self.another_commit_s_version()

    def test_the_same_with_origin_s_tag_fetched_here_already(self):
        self.another_commit_s_version("fetch", "-q", "--tags", "origin")

    def test_an_origin_without_atomic_pushes_gets_the_version(self):
        self.with_origin()
        git(self.origin, "config", "receive.advertiseAtomic", "false")
        made = self.unpublished()
        self.stage()
        self.assertEqual((self.rev(self.origin, "main"), self.rev(self.origin, "v1.1.0")), (made, made))

    def test_a_tag_dropped_everywhere_is_made_again(self):
        self.with_origin()
        self.unpublished()
        git(self.main, "tag", "-d", "v1.1.0")
        self.stage()
        self.assertEqual(self.commands(), [("make",), ("make",)])

    def test_origin_offline_on_the_retry_keeps_the_tag_the_command_and_the_cause(self):
        self.with_origin()
        made = self.unpublished()
        git(self.main, "remote", "set-url", "origin", str(self.main.parent / "gone.git"))
        with self.assertRaisesRegex(self.flow.FlowError, rf"(?s)^v1.1.0 is tagged at {made[:12]} \(pushed or not: "
                                    r"unknown\): `.*finish-release 5`.*gone.git"):
            self.stage()
        git(self.main, "tag", "-d", "v1.1.0")  # and with the tag gone: nobody can say it was dropped
        with self.assertRaisesRegex(self.flow.FlowError, "(?s)^v1.1.0 is tagged at .*unknown.*finish-release 5`"):
            self.stage()
        self.assertEqual((self.commands(), len(self.keys)), ([("make",)], 1))

    def test_origin_that_moved_on_is_merged_by_a_person_and_no_commit_is_lost(self):
        other = self.with_origin()
        made = self.unpublished()  # the stand-in pushes nothing
        self.commit(other, "theirs.txt", "x\n")
        git(other, "push", "-q", "origin", "HEAD:main")
        self.commit(self.main, "hotfix.txt", "x\n")  # a person's, on staging here
        hotfix = self.rev(self.main, "HEAD")
        with self.assertRaisesRegex(self.flow.FlowError, "not pushed: origin/main moved on without it") as e:
            self.stage()
        self.assertNotIn("reset", str(e.exception))
        pull, finish = str(e.exception).split("`")[1::2]
        self.assertIn("finish-release 5", finish)
        self.assertIn(f'-C "{self.main}"', pull)
        subprocess.run(pull, shell=True, check=True, capture_output=True)
        self.unpublished()  # the merge and the tag go to origin, publishing fails once more
        self.assertEqual(self.rev(self.origin, "main"), self.rev(self.main, "main"))
        self.stage()
        self.assertEqual(self.commands(), [("make",)] + [("publish", "1.1.0", made)] * 2)
        self.assertEqual(self.rev(self.origin, "v1.1.0"), made)
        for commit in (made, hotfix, self.rev(other, "HEAD")):
            self.assertTrue(self.contains(self.origin, "main", commit))
            self.assertTrue(self.contains(self.origin, "dev", commit))

    def test_a_local_commit_on_top_of_the_version_is_not_pushed_with_it(self):
        self.with_origin()
        made = self.unpublished()
        self.commit(self.main, "hotfix.txt", "x\n")
        self.stage()
        self.assertEqual((self.rev(self.origin, "main"), self.rev(self.origin, "v1.1.0")), (made, made))
        self.assertTrue(self.contains(self.origin, "dev", made))
        self.assertTrue((self.main / "hotfix.txt").exists())


# The project's own versions handlers: new-version commits the version's file, published logs what it was given and
# fails while the file `fail` stands beside the log.
RELEASE_HANDLERS = """import os, subprocess
from pathlib import Path


def prepare(api, payload):
    root = api.project.root
    (root / "VERSION").write_text(payload["version"], encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "VERSION"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", "version " + payload["version"]], check=True)


def published(api, payload):
    log = Path(os.environ["PUBLISH_LOG"])
    with open(log, "a", encoding="utf-8") as f:
        f.write(payload["version"] + " " + payload["commit"] + "\\n")
    if (log.parent / "fail").exists():
        raise api.EchoError("the package registry is down")
"""


class ReleasePublishTests(EndToEnd):
    """A release whose version was made and not published, with the real versions, an origin and the runner's steps:
    `matt-flow finish-release` pushes what origin lacks, publishes the same version again and merges staging back."""
    DEV = "develop"

    def setUp(self):
        super().setUp()
        self.p.write("_echo/local/src/release.py", RELEASE_HANDLERS)
        doc = self.local()
        doc["configure"]["pr"]["staging"] = "main"
        doc["configure"]["versions"] = {"scheme": "counter"}
        doc["contrib"] = {"versions:new-version": [{"id": "file", "run": "release:prepare"}],
                          "versions:published": [{"id": "log", "run": "release:published"}]}
        self.p.local(doc)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "versions")
        git(self.repo, "switch", "-q", self.DEV)
        git(self.repo, "merge", "-q", "--no-edit", "main")
        git(self.repo, "push", "-q", "origin", "main", self.DEV)
        git(self.repo, "switch", "-q", "main")
        self.log, self.broken = self.tmp / "published.log", self.tmp / "fail"
        self.tid = int(self.run_echo("tasks", "add", "Release", "--type", "release").strip())
        self.run_echo("tasks", "release", str(self.tid))
        self.slot = Path(self.step("prepare", self.tid)["cwd"])
        # the gate passed: the tested commit is dev, only the staging step is left
        (self.slot / "feature.txt").write_text("x\n", encoding="utf-8")
        git(self.slot, "add", "feature.txt")
        git(self.slot, "commit", "-q", "-m", "feature")
        git(self.slot, "push", "-q", "origin", f"HEAD:{self.DEV}")
        self.run_echo("tasks", "field", str(self.tid), "tested", json.dumps(git(self.slot, "rev-parse", "HEAD")))

    def env(self) -> dict:
        return {**super().env(), "PUBLISH_LOG": str(self.tmp / "published.log")}

    def published(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def blocked(self) -> str:
        self.assertEqual(self.task(self.tid)["status"], "blocked")
        log = json.loads(self.run_echo("tasks", "log", str(self.tid), "--json"))
        return next(e["reason"] for e in reversed(log) if e["event"] == "moved" and e["new"] == "blocked")

    def finish_again(self) -> None:
        self.run_echo("matt-flow", "finish-release", str(self.tid))
        self.step("prepare", self.tid)
        self.script_turn(self.tid)

    def assert_released(self, commit: str) -> None:
        task = self.task(self.tid)
        self.assertEqual((task["status"], task["fields"].get("version"), task["fields"].get("released")),
                         ("done", "v1", True), task["sections"])
        self.assertEqual(git(self.origin, "tag"), "v1")
        self.assertEqual(git(self.origin, "rev-parse", "v1^{commit}"), commit)
        self.assertEqual(git(self.origin, "rev-parse", "main"), commit)  # no commit added
        self.assertTrue(self.ancestor(self.origin, self.DEV, commit))  # merged back
        self.assertEqual(git(self.repo, "for-each-ref", "refs/echo"), "")  # nothing is left to take up

    def test_a_version_whose_publishing_failed_is_published_again(self):
        self.broken.touch()
        self.hand_in(self.tid)
        commit = git(self.origin, "rev-parse", "v1^{commit}")
        why = self.blocked()
        self.assertIn("the package registry is down", why)
        self.assertIn(f"v1 is tagged at {commit[:12]} and pushed", why)
        self.assertIn(f"`python _echo/client/echo.py matt-flow finish-release {self.tid}`", why)
        self.assertNotIn("versions publish", why)  # one command, not two
        self.assertFalse(self.ancestor(self.origin, self.DEV, commit))
        refs = git(self.origin, "show-ref")
        self.finish_again()  # not fixed yet: blocked again for the same reason, in the same state
        self.assertEqual(self.blocked(), why)
        self.assertEqual(git(self.origin, "show-ref"), refs)  # no commit, no tag, dev as it was
        self.assertEqual((git(self.repo, "tag"), git(self.repo, "rev-parse", "main")), ("v1", commit))
        self.assertFalse({"version", "released"} & set(self.task(self.tid)["fields"]))
        self.broken.unlink()
        self.finish_again()
        self.assert_released(commit)
        self.assertEqual(self.published(), [f"1 {commit}"] * 3)

    def test_a_version_another_clone_made_of_the_tested_commit_is_left_alone(self):
        tested = git(self.slot, "rev-parse", "HEAD")
        git(self.slot, "push", "-q", "origin", "HEAD:main", "HEAD:refs/tags/v1")  # the tag is not here yet
        self.hand_in(self.tid)
        self.assertIn("HEAD is already v1", self.blocked())
        self.finish_again()  # the tag is here now, `versions make` fetched it
        self.assertIn("HEAD is already v1", self.blocked())
        self.assertEqual((self.published(), git(self.origin, "rev-parse", "main", "v1").split()), ([], [tested] * 2))

    def test_a_version_whose_push_failed_is_pushed_then_published(self):
        git(self.repo, "remote", "set-url", "--push", "origin", str(self.tmp / "missing.git"))
        self.hand_in(self.tid)
        commit = git(self.repo, "rev-parse", "v1^{commit}")
        self.assertIn(f"v1 is tagged at {commit[:12]} but not pushed", self.blocked())
        self.assertIn(f"matt-flow finish-release {self.tid}`", self.blocked())
        self.assertEqual((self.published(), git(self.origin, "tag")), ([], ""))
        git(self.repo, "remote", "set-url", "--push", "origin", str(self.origin))
        self.finish_again()
        self.assert_released(commit)
        self.assertEqual(self.published(), [f"1 {commit}"])


class NoSquashTests(TestCase):
    """matt-flow merges every PR with a merge commit: no `--squash` left in the unit."""

    def test_no_squash_is_left_in_matt_flow(self):
        hits = sorted(str(p.relative_to(SOURCE)) for p in SOURCE.rglob("*") if p.is_file()
                      and p.suffix in (".py", ".md", ".json") and p.name != Path(__file__).name
                      and "--squash" in p.read_text(encoding="utf-8", errors="replace"))
        self.assertEqual(hits, [])


class MattFlowPlanTests(TestCase):
    """`matt-flow plan` alone: the tasks it makes, nothing runs (no origin, no runner); one project for the class."""

    @classmethod
    def setUpClass(cls):
        cls.p = testkit.Project(["matt-flow"], local={"requires": {"matt-flow": ">=1"}})
        cls.addClassCleanup(cls.p.close)
        cls.repo = cls.p.root

    def run_echo(self, *args) -> subprocess.CompletedProcess:
        r = self.p.run(*args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def plan_calls(self, plan: dict) -> tuple[int, str, list]:
        """`flow.plan` with `tasks` replaced by a recorder (no task is made): (exit code, stderr, the calls)."""
        path = self.p.write("plan.json", json.dumps(plan))
        flow, calls = fresh("flow"), []
        flow.bind(self.p.api("matt-flow"))
        flow.tasks = lambda *a: calls.append(list(a)) or {"id": len(calls)}
        try:
            flow.plan(path)
        except flow.FlowError as e:
            return 1, str(e), calls
        return 0, "", calls

    def test_help_lists_every_command(self):
        for cmd in ("plan", "pick", "finish-release", "merged-dev"):
            r = self.p.run("matt-flow", cmd, "--help")
            self.assertEqual((r.returncode, r.stderr), (0, ""), cmd)
            self.assertIn(f"usage: matt-flow {cmd}", r.stdout)
            self.assertIn("plan FILE.json", r.stdout)

    def test_a_missing_or_bad_plan_file_is_a_one_line_error(self):
        cases = [(None, "plan file not found", None), ('{"name": "p",\n  "unit": }', "is not valid JSON", "line 2, column 11"),
                 ("[]", "is not a JSON object", None), ("null", "is not a JSON object", None),
                 (b'{"name": "\xef\xf0\xe8"}', "is not UTF-8", "byte")]
        for i, (text, word, detail) in enumerate(cases):
            path = self.p.root / f"bad{i}.json"
            if isinstance(text, bytes):
                path.write_bytes(text)
            elif text is not None:
                path.write_text(text, encoding="utf-8")
            r = self.p.run("matt-flow", "plan", str(path))
            self.assertEqual((r.returncode, r.stdout), (1, ""), path.name)
            self.assertEqual(len(r.stderr.splitlines()), 1, r.stderr)  # no traceback, nothing beside the line
            self.assertIn(word, r.stderr)
            self.assertIn(str(path), r.stderr)
            if detail:
                self.assertIn(detail, r.stderr)

    def test_plan_makes_tasks_with_the_priority(self):
        plan = {"name": "p", "unit": "u", "priority": 2,
                "tasks": [{"key": "a", "title": "A", "model_tag": "medium", "body": "x", "priority": 5}]}
        (self.repo / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        made = json.loads(self.run_echo("matt-flow", "plan", "plan.json").stdout)
        prio = {t["id"]: t["priority"] for t in json.loads(self.run_echo("tasks", "list", "--json").stdout)}
        self.assertEqual(prio, {1: 5, 2: 5, 3: 5, **dict.fromkeys(  # the chain's last four: the highest
            (made["end"], made["merge"], made["post_merge"], made["land"]), 5)})

    def priorities(self, plan: dict) -> dict:
        """title -> the priority field the plan gives it (None: no field), without making any task."""
        plan = {"unit": "u", **plan, "tasks": [{"model_tag": "medium", **t} for t in plan["tasks"]]}
        code, err, calls = self.plan_calls(plan)
        self.assertEqual(code, 0, err)
        out = {}
        for c in calls:
            if c[0] == "add":
                fields = [c[i + 1] for i, x in enumerate(c) if x == "--field"]
                out[c[1]] = next((int(f.split("=")[1]) for f in fields if f.startswith("priority=")), None)
        return out

    @staticmethod
    def last(got: dict) -> set:
        """The priorities the chain's last four tasks have (one, when they share it)."""
        return {got[t] for t in ("Finish: p", "Merge into dev: p", "Tests after the merge: p", "Land: p")}

    def test_plan_priority_of_a_task_falls_back_to_the_plans(self):
        got = self.priorities({"name": "p", "priority": 2, "tasks": [
            {"key": "a", "title": "A", "priority": 5}, {"key": "b", "title": "B", "after": ["a"]},
            {"key": "c", "title": "C", "priority": 0, "after": ["a"]}]})
        self.assertEqual({t: got[t] for t in ("A", "Tests: A", "Owner check: A")}, dict.fromkeys(
            ("A", "Tests: A", "Owner check: A"), 5))
        self.assertEqual({got[t] for t in ("B", "Tests: B", "Owner check: B")}, {2})
        self.assertEqual({got[t] for t in ("C", "Tests: C", "Owner check: C")}, {None})  # its own 0 beats the plan's 2
        self.assertEqual(self.last(got), {5})  # the highest of the plan and its tasks

    def test_the_chains_last_tasks_get_the_highest_priority_even_with_only_per_task_ones(self):
        got = self.priorities({"name": "p", "tasks": [
            {"key": "a", "title": "A", "priority": 5}, {"key": "b", "title": "B", "priority": 3, "after": ["a"]}]})
        self.assertEqual(self.last(got), {5})
        got = self.priorities({"name": "p", "tasks": [{"key": "a", "title": "A", "priority": -4}]})
        self.assertEqual(self.last(got), {-4})
        got = self.priorities({"name": "p", "priority": 2, "tasks": [{"key": "a", "title": "A", "priority": 1}]})
        self.assertEqual(self.last(got), {2})  # the plan's own is the highest here
        got = self.priorities({"name": "p", "tasks": [{"key": "a", "title": "A"}]})
        self.assertEqual(self.last(got), {None})  # no priority anywhere: none written

    def test_plan_priority_is_checked_before_any_task_is_made(self):
        for bad in ("high", 11, True):
            code, err, calls = self.plan_calls({"name": "q", "unit": "u", "tasks": [
                {"key": "a", "title": "A", "model_tag": "medium", "priority": bad}]})
            self.assertEqual(code, 1)
            self.assertIn("priority must be an integer from -10 to 10", err)
            self.assertEqual(calls, [])  # refused before any task is made


class MattFlowKeysTests(TestCase):
    """The key `dev` of matt-flow's types (`exclusive`), as the runner's take() keeps it (runner's Probe: it launches
    nothing): a chain's merge-dev, post-merge-tests and land hold it in a row, a red round back to merge-dev too; the
    next chain's merge-dev and a release wait; a release holds `dev` and `staging`, blocked too."""

    def setUp(self):
        loop = module("runner.loop")

        class Probe(loop.Runner):
            def launch(self, tid, message="", resume=False):
                rid = self.runs.add_run(tid, backend="script", model="local stand agent", cwd=str(self.root))
                self.store.mark_started(tid, rid)
                self.taken.append(tid)
                return True

        p = self.project(units=["matt-flow", "runner"], local={
            "requires": {"matt-flow": ">=1", "runner": ">=1"},
        })
        api = p.api("runner")
        self.store = module("tasks.store").Store(api, scoped=False)
        self.addCleanup(self.store.close)
        self.runner = Probe(api, self.store, {**api.settings, "threads": 4}, out=io.StringIO())
        self.runner.taken = []

    def add(self, title, type_, deps=(), **fields) -> int:
        return self.store.add(title, type_, deps=deps, fields=fields)

    def chain(self, name) -> tuple[int, int, int, int]:
        """chain-end, merge-dev, post-merge-tests, land, as `matt-flow plan` makes them after the work; released."""
        end = self.add(f"Finish: {name}", "chain-end")
        merge = self.add(f"Merge into dev: {name}", "merge-dev", [end])
        post = self.add(f"Tests after the merge: {name}", "post-merge-tests", [merge], merge=merge)
        land = self.add(f"Land: {name}", "land", [post], merge=merge)
        self.release(land)
        return end, merge, post, land

    def release(self, tid):
        for t in self.store.release_order(tid):
            self.store.move(t, "open")
        self.store.released(tid, "static")

    def end_run(self, tid):
        for run in self.runner.runs.open_runs():
            if run["task"] == tid:
                self.runner.runs.end_run(run["id"], "ended", 0)

    def done(self, tid):
        self.end_run(tid)
        self.store.move(tid, "done")

    def take(self) -> list[int]:
        before = len(self.runner.taken)
        self.runner.take()
        return self.runner.taken[before:]

    def waits(self, tid):
        w = self.store.exclusion().waits(tid)
        return w and w["text"]

    def test_one_chain_into_dev_at_a_time_from_its_merge_to_its_landing(self):
        self.assertEqual({t: self.store.get(t, exclusion=True)["exclusive"]["keys"] for t in self.chain("a")[1:]},
                         {2: ["dev"], 3: ["dev"], 4: ["dev"]})
        b_end, b_merge, b_post, b_land = self.chain("b")
        self.assertEqual(self.take(), [1, b_end])  # the chain-ends hold no key
        self.done(1)
        self.done(b_end)
        self.assertEqual(self.take(), [2])  # one merge-dev: the lower id
        self.assertEqual(self.waits(b_merge), "waits for dev held by #2")
        self.done(2)
        self.assertEqual(self.take(), [3])  # handed on to post-merge-tests with no gap
        self.assertEqual(self.waits(b_merge), "waits for dev held by #3")
        release = self.add("Release", "release")
        self.release(release)
        self.assertEqual(self.take(), [])
        self.assertIn("waits for dev held by #3", self.waits(release))

        self.end_run(3)  # red: post-merge-tests gives the work back to merge-dev and opens itself again
        self.store.move(2, "repeat")
        self.store.move(3, "open")
        self.assertEqual(self.take(), [2])  # merge-dev's round inside its own chain's hold
        self.assertEqual(self.waits(b_merge), "waits for dev held by #2")  # merge-dev going again holds it
        self.done(2)
        self.assertEqual(self.take(), [3])
        self.done(3)
        self.assertEqual(self.take(), [4])
        self.assertEqual(self.waits(b_merge), "waits for dev held by #4")
        self.done(4)
        self.assertEqual(self.take(), [b_merge])  # free: the lower id of the two waiting
        self.assertIn(f"held by #{b_merge}", self.waits(release))
        for t in (b_merge, b_post):
            self.done(t)
            self.take()
        self.end_run(b_land)  # refused by GitHub: tried again later (open), the key still held
        self.store.move(b_land, "open")
        self.assertEqual(self.waits(release), f"waits for dev held by #{b_land}")
        self.assertEqual(self.take(), [b_land])
        self.end_run(b_land)  # the fifth refusal: blocked, still holding
        self.store.move(b_land, "blocked")
        self.assertEqual(self.take(), [])
        self.assertEqual(self.waits(release), f"waits for dev held by #{b_land}")
        self.store.move(b_land, "open")  # a person fixed it
        self.assertEqual(self.take(), [b_land])
        self.done(b_land)
        self.assertEqual(self.take(), [release])

    def test_a_release_running_holds_off_the_merges_of_both_chains(self):
        release = self.add("Release", "release")
        self.release(release)
        self.assertEqual(self.take(), [release])
        a, b = self.chain("a"), self.chain("b")
        self.assertEqual(self.take(), [a[0], b[0]])
        self.done(a[0])
        self.done(b[0])
        self.assertEqual(self.take(), [])
        self.assertEqual([self.waits(t[1]) for t in (a, b)], [f"waits for dev held by #{release}"] * 2)
        self.done(release)
        self.assertEqual(self.take(), [a[1]])
        self.assertEqual(self.waits(b[1]), f"waits for dev held by #{a[1]}")

    def test_a_release_holds_dev_and_staging_until_it_is_dropped_blocked_too(self):
        release = self.add("Release", "release")
        self.release(release)
        self.assertEqual(self.store.get(release, exclusion=True)["exclusive"]["keys"], ["dev", "staging"])
        self.assertEqual(self.take(), [release])
        self.end_run(release)
        self.store.move(release, "blocked")
        old = self.add("Merge into dev: old", "merge-dev")  # a chain planned before: its one merge-dev holds dev too
        self.release(old)
        other = self.add("Release 2", "release")
        self.release(other)
        self.assertEqual(self.take(), [])
        self.assertEqual(self.waits(old), f"waits for dev held by #{release}")
        self.assertIn(f"held by #{release}", self.waits(other))
        self.store.move(release, "dropped")
        self.assertEqual(self.take(), [old])
        self.assertEqual(self.waits(other), f"waits for dev held by #{old}")


class StatusReportTests(TestCase):
    """matt-flow's versions:report in `versions status`: the chains merged into dev and not yet in staging, hung on
    their merge lines with the PR's link, and the release task as one card through its life."""

    def setUp(self):
        self.p = p = self.project(units=["matt-flow"], local={
            "requires": {"matt-flow": ">=1"},
            "configure": {"pr": {"dev": "dev", "staging": "main"}}})
        p.git("remote", "add", "origin", "https://github.com/acme/demo.git")
        self.commit("echo", 1, {"README": "x\n"})
        p.git("checkout", "-q", "-b", "dev")
        self.commit("#1 Finish: feature B (#42)", 2, {"b.txt": "b\n"})
        self.commit("fix: after release", 3, {"fix.txt": "x\n"})

    def commit(self, message: str, day: int, files: dict[str, str]) -> None:
        """A commit dated `day` of January 2001 (the same dates in every run)."""
        for name, text in files.items():
            self.p.write(name, text)
        self.p.git("add", "-A")
        when = f"2001-01-{day:02d}T00:00:00Z"
        subprocess.run(["git", "-C", str(self.p.root), "commit", "-q", "-m", message], check=True,
                       capture_output=True, env={**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})

    def echo(self, *args: str) -> str:
        r = self.p.run(*args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def status(self) -> tuple[list[str], dict]:
        data = json.loads(self.echo("versions", "status", "--json"))
        self.assertEqual(data["problems"], [])
        return module("versions.status").render(data), data

    def test_the_chain_and_the_link_hang_on_the_merge_line(self):
        tid = int(self.echo("tasks", "add", "Do the work", "--model-tag", "medium").strip())
        self.echo("tasks", "field", str(tid), "chain", "chain/login")
        rel = int(self.echo("tasks", "add", "Release", "--type", "release").strip())
        lines, data = self.status()
        hung = next(i for c in data["in_dev"]["commits"] for i in c.get("items", []) if i["id"] == "#1")
        self.assertEqual((hung["title"], hung["state"], hung["detail"]),
                         ("Finish: feature B", "in dev", "chain/login, not in staging"))  # the direct fix: none
        self.assertNotIn("#1", [i["id"] for i in data["in_dev"]["items"]])  # hung on its commit, not a second card
        self.assertIn("  #1 Finish: feature B (#42) · 2001-01-02 · chain/login, not in staging", lines)
        release = next(i for i in data["in_dev"]["staging_report"]["items"] if i["id"] == f"#{rel}")
        self.assertEqual((release["title"], release["state"], release["detail"]), ("Release", "draft", "not released"))
        self.assertNotIn(f"#{rel}", [i["id"] for i in data["in_work"]["items"]])  # matt-flow's card, once
        self.assertIn(f"    #{rel} Release", lines)
        self.assertIn("      draft: not released", lines)
        verbose = module("versions.status").render(data, verbose=True)
        self.assertIn("  #1 Finish: feature B (#42) · 2001-01-02 · chain/login, not in staging · "
                      "https://github.com/acme/demo/pull/42", verbose)

    def test_a_real_merge_commit_is_named_too(self):
        self.commit("Merge pull request #77 from acme/chain/login", 4, {"merge.txt": "m\n"})
        lines, data = self.status()
        item = next(i for c in data["in_dev"]["commits"] for i in c.get("items", []) if i["id"] == "chain/login")
        self.assertEqual((item["title"], item["detail"], item["link"]),
                         ("Merge pull request #77 from acme/chain/login", "chain/login, not in staging",
                          "https://github.com/acme/demo/pull/77"))
        self.assertIn("  Merge pull request #77 from acme/chain/login · 2001-01-04 · chain/login, not in staging",
                      lines)

    def test_a_release_is_one_card_through_its_life(self):
        self.echo("tasks", "add", "A filler", "--model-tag", "medium")
        rel = int(self.echo("tasks", "add", "Release", "--type", "release").strip())  # id 2: not the commit's #1
        self.echo("tasks", "release", str(rel))

        def mine(data: dict) -> list[dict]:
            cards = data["in_work"]["items"] + data["in_dev"]["items"] + data["in_dev"]["staging_report"]["items"]
            return [i for i in cards if i["id"] == f"#{rel}"]

        lines, data = self.status()
        self.assertEqual([i["state"] for i in mine(data)], ["open"])
        for st in ("work", "blocked"):
            self.echo("tasks", "move", str(rel), st, *(["--reason", "the tests fail at dev"] if st == "blocked" else []))
            lines, data = self.status()
            self.assertEqual(len(mine(data)), 1, st)  # never twice: tasks leaves the card to matt-flow
            self.assertEqual(mine(data)[0]["source"], "matt-flow:chains")
        self.assertEqual((mine(data)[0]["state"], mine(data)[0]["detail"]), ("blocked", "the tests fail at dev"))
        self.assertIn("      blocked: the tests fail at dev", lines)
