import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import unittest.mock
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from echo_lib.install import install
from tests.helpers import git, tags

SOURCE = Path(__file__).resolve().parent.parent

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
    print(json.dumps({"state": pr["state"], "mergeCommit": {"oid": pr["merge"]} if pr.get("merge") else None}))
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
    g("checkout", "-q", "-B", base, "origin/" + base)
    message = "Merge " + head + " into " + base
    if "--body" in args:
        message += "\\n\\n" + args[args.index("--body") + 1]
    g("merge", "-q", "--no-ff", "-m", message, "origin/" + head)
    g("push", "-q", "origin", base)
    state[head]["state"] = "MERGED"
    state[head]["merge"] = subprocess.run(["git", "-C", os.environ["FAKE_GH_CLONE"], "rev-parse", "HEAD"],
                                          capture_output=True, text=True).stdout.strip()
    used = subprocess.run(["git", "worktree", "list", "--porcelain"], capture_output=True, text=True).stdout
    if "--delete-branch" in args and "branch refs/heads/" + head + "\\n" in used:  # as gh does
        json.dump(state, open(path, "w", encoding="utf-8"))
        print("failed to delete local branch " + head + ": used by worktree", file=sys.stderr)
        sys.exit(1)
json.dump(state, open(path, "w", encoding="utf-8"))
"""

# Agent stand-in: works by the task's type; logs what it was given.
FAKE_AGENT = """import json, os, subprocess, sys
prompt = sys.stdin.read()
tid = os.environ["ECHO_TASK_SCOPE"]
def tasks(*a):  # as `echo.py run tasks` runs it, without echo.py's own process
    r = subprocess.run([sys.executable, "_echo/scripts/tasks.py", *a], capture_output=True, text=True,
                       encoding="utf-8", env={**os.environ, "ECHO_ROOT": os.getcwd()})
    return r.stdout
def commit(name, text):
    with open(name, "a", encoding="utf-8") as f:
        f.write(text + "\\n")
    subprocess.run(["git", "add", name], check=True)
    subprocess.run(["git", "commit", "-q", "-m", name + ": " + text], check=True)
t = json.loads(tasks("show", tid, "--json"))
with open(os.environ["AGENT_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"task": int(tid), "type": t["type"], "resume": bool(os.environ["ECHO_AGENT_RESUME"]),
                        "cwd": os.getcwd(), "prompt": prompt}) + "\\n")
if t["type"] == "work":
    if not os.environ["ECHO_AGENT_RESUME"]:
        commit("task" + tid + ".txt", "work")
        if t["title"] == "Tested":
            commit("t.fake", "t1 group=g1\\nv1")  # no speed tags: v1's first run measures it very-slow
        if t["title"] == "Login API":
            tasks("finding", tid, "the session cache is global")
        if t["title"] == "Login form":
            open("left.txt", "w", encoding="utf-8").write("not committed\\n")
    elif "uncommitted changes" in prompt:
        subprocess.run(["git", "add", "left.txt"], check=True)
        subprocess.run(["git", "commit", "-q", "-m", "left.txt"], check=True)
    elif "run mattflow pick" in prompt:
        subprocess.run([sys.executable, "_echo/echo.py", "run", "mattflow", "pick", tid, "fake:b1"], check=True)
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
        if os.environ.get("FAKE_RED_AFTER_MERGE"):  # t1 fails once on the merged code
            with open(os.environ["FAKE_FAIL_ONCE"], "w", encoding="utf-8") as f:
                f.write("t1")
    tasks("section", tid, "result", "resolved task1.txt, both sides" if merging else "merged cleanly")
tasks("move", tid, "done")
"""

# An echo:merged-dev subscriber: writes its arguments.
ON_MERGED = """import os, sys
open(os.environ["MERGED_LOG"], "a", encoding="utf-8").write(" ".join(sys.argv[1:]) + "\\n")
"""

# Cheap-model stand-in for choosing findings: keeps the first one.
PICK = """import os, sys
if os.listdir("."):  # the picker runs in an empty folder, away from the project
    sys.exit(1)
print(sys.stdin.read().split("<notes>\\n")[1].split("- ")[1].splitlines()[0])
"""


# no automatic gc or maintenance in the test projects: each started a git process after many commands
QUIET_GIT = (("gc.auto", "0"), ("maintenance.auto", "false"))


def keep_guards(repo: Path) -> None:
    """Of the git hooks' checks only the guards matt-flow's commits and pushes must pass: echo's other checks (the
    catalog, the knowledge, the tests' lint) test nothing of matt-flow's and took seconds on every commit."""
    path = repo / "_echo/triggers.txt"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    guards = ("checks/slot_guard.py", "checks/pr_push_guard.py")
    path.write_text("".join(l for l in lines if not l.startswith("git:") or l.split()[1] in guards), encoding="utf-8")


class EndToEnd(unittest.TestCase):
    """A project with matt-flow and the runner, its origin and a clone; the fake agent and gh. No tests of its own:
    the classes below split the end-to-end tests, so that each class (one process, run beside the others) runs
    only a few."""
    # the project's dev branch (`branches.dev`); chains start from it and end in it. The chain and the syncs run with
    # develop, a dev branch ahead of main; main as dev: the tests-bundle classes land in it, and one sync runs with it
    # (MattFlowHumanCheckTests)
    DEV = "main"

    @classmethod
    def setUpClass(cls):  # the project, its origin and a clone are the same for every test: made once, copied
        template = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(template.cleanup)
        cls.template = Path(template.name).resolve()
        cls.make_template(cls.template)

    @classmethod
    def make_template(cls, tmp: Path) -> None:
        """repo (installed, committed, pushed), origin.git and clone in tmp; the fake agent and pick stay there (the
        config names them), every test gets its own copies of the three folders."""
        origin = tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        for k, v in QUIET_GIT:
            git(origin, "config", k, v)
        repo = tmp / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false"), *QUIET_GIT):
            git(repo, "config", k, v)
        install(SOURCE, repo, ["matt-flow", "runner"])
        (tmp / "agent.py").write_text(FAKE_AGENT, encoding="utf-8")
        (tmp / "pick.py").write_text(PICK, encoding="utf-8")
        (repo / "_echo/scripts/on_merged.py").write_text(ON_MERGED, encoding="utf-8")
        keep_guards(repo)
        with (repo / "_echo/triggers.txt").open("a", encoding="utf-8") as f:
            f.write("echo:merged-dev scripts/on_merged.py\n")
        (repo / "_echo/config.json").write_text(json.dumps({
            "slots": 3, "pr": {"gh_user": "owner"},
            **({"branches": {"dev": cls.DEV, "staging": "no-such-staging"}} if cls.DEV != "main" else {}),
            "tiers": {t: {"agent": "script", "model": str(tmp / "agent.py")} for t in ("junior", "middle", "senior")},
            "runner": {"poll_seconds": 0.2},
            "mattflow": {"findings_agent": "script", "findings_model": str(tmp / "pick.py")}}), encoding="utf-8")
        git(repo, "add", "-A")  # the template's own commits and pushes skip the hooks: they test nothing of them
        git(repo, "commit", "-q", "--no-verify", "-m", "echo")
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "-q", "--no-verify", "-u", "origin", "main")
        git(repo, "remote", "set-head", "origin", "main")
        if cls.DEV != "main":  # the dev branch is ahead of main: a chain made from main would miss its file
            git(repo, "switch", "-q", "-c", cls.DEV)
            (repo / "dev-only.txt").write_text("x\n", encoding="utf-8")
            git(repo, "add", "dev-only.txt")
            git(repo, "commit", "-q", "--no-verify", "-m", "dev")
            git(repo, "push", "-q", "--no-verify", "origin", cls.DEV)
            git(repo, "switch", "-q", "main")
        clone = tmp / "clone"
        subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
        for k, v in (("user.email", "t@t"), ("user.name", "t"), *QUIET_GIT):
            git(clone, "config", k, v)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo, self.origin, self.clone = self.tmp / "repo", self.tmp / "origin.git", self.tmp / "clone"
        for folder in (self.repo, self.origin, self.clone):
            shutil.copytree(self.template / folder.name, folder)
        for folder in (self.repo, self.clone):
            git(folder, "remote", "set-url", "origin", str(self.origin))
        (self.tmp / "gh.py").write_text(FAKE_GH, encoding="utf-8")
        self.agent_log = self.tmp / "agent.jsonl"
        self.gh_log = self.tmp / "gh.jsonl"

    def env(self) -> dict:
        e = {**os.environ, "AGENT_LOG": str(self.agent_log), "ECHO_GH": str(self.tmp / "gh.py"),
             "FAKE_GH_LOG": str(self.gh_log), "FAKE_GH_STATE": str(self.tmp / "gh.json"),
             "FAKE_GH_CLONE": str(self.clone), "MERGED_LOG": str(self.tmp / "merged.log")}
        for k in ("ECHO_ROOT", "ECHO_TASK_SCOPE"):
            e.pop(k, None)
        return e

    def run_echo(self, *args) -> str:
        r = subprocess.run([sys.executable, "_echo/echo.py", "run", *args], cwd=self.repo, capture_output=True,
                           text=True, encoding="utf-8", env=self.env(), timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def task(self, tid: int) -> dict:  # a read: tasks.py as `echo.py run` runs it, without echo.py's own process
        r = subprocess.run([sys.executable, "_echo/scripts/tasks.py", "show", str(tid), "--json"], cwd=self.repo,
                           capture_output=True, text=True, encoding="utf-8",
                           env={**self.env(), "ECHO_ROOT": str(self.repo)}, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def step(self, step: str, tid: int, fails: bool = False):
        """The type's prepare or finish of task `tid`, as the runner calls it; fails: its error text."""
        r = subprocess.run([sys.executable, "_echo/scripts/mattflow.py", step], input=json.dumps({"task": self.task(tid)}),
                           cwd=self.repo, capture_output=True, text=True, encoding="utf-8", env=self.env(), timeout=300)
        if fails:
            self.assertNotEqual(r.returncode, 0, r.stdout)
            return r.stderr
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout) if step == "prepare" else None

    def script_turn(self, tid: int) -> None:
        """The script session prepare gave the task, as the runner runs it: its wait cleared, then handed in."""
        self.run_echo("tasks", "field", str(tid), "retry", "--remove")
        self.hand_in(tid)

    def hand_in(self, tid: int) -> None:
        """Task `tid` handed in by the agent of its run, its finish, then done if the finish left it in work: as the
        runner does it."""
        self.run_echo("tasks", "move", str(tid), "work")
        rid = int(self.runner_db(f"print(db.add_run({tid}, backend='script'))"))
        agent = {**self.env(), "ECHO_TASK_SCOPE": str(tid), "ECHO_TASK_RUN": str(rid)}
        r = subprocess.run([sys.executable, "_echo/echo.py", "run", "tasks", "move", str(tid), "done"], cwd=self.repo,
                           capture_output=True, text=True, encoding="utf-8", env=agent, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.task(tid)["status"], self.task(tid)["handed_in"]["run"]), ("work", rid))
        self.runner_db(f"db.end_run({rid}, 'ended', 0)")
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
        self.runner_db(f"db.add_run({tid}, backend='script')" if on else
                       f"[db.end_run(r['id'], 'ended', 0) for r in db.open_runs() if r['task'] == {tid}]")

    def ancestor(self, where: Path, ref: str, commit: str) -> bool:
        return subprocess.run(["git", "-C", str(where), "merge-base", "--is-ancestor", commit, ref]).returncode == 0

    def merge_count(self, where: Path, ref: str) -> int:
        out = subprocess.run(["git", "-C", str(where), "rev-list", "--merges", "--count", ref], capture_output=True,
                             text=True).stdout
        return int(out or 0)

    def runner_db(self, act: str) -> str:
        """`act` (Python, with `db`) on the runner's tables, through the runner's own code; its output."""
        code =("import sys; from pathlib import Path; sys.path[:0] = ['_echo/scripts', '_echo']\n"
                "from tasks_lib.store import Store\nfrom runner_lib.db import RunnerDB\n"
                f"db = RunnerDB(Store(Path('.').resolve()))\n{act}\n")
        r = subprocess.run([sys.executable, "-c", code], cwd=self.repo, capture_output=True, text=True,
                           encoding="utf-8", env=self.env())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def plan_one(self) -> None:
        """A chain of one task: work 1, tests 2, check 3, end 4, merge 5, post-merge-tests 6, land 7; a sync is 8 (chain #5: up to merge-dev)."""
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "login", "unit": "u", "tasks": [{"key": "api", "title": "Login API",
                                                                         "tier": "middle", "body": "x"}]}),
                        encoding="utf-8")
        self.run_echo("mattflow", "plan", str(plan))
        self.run_echo("tasks", "release", "5")


class MattFlowTests(EndToEnd):
    DEV = "develop"

    @tags("cpu-mid", "disk-mid")  # an install, a runner and several git repos in processes of their own
    def test_chain_from_plan_to_dev(self):
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "login", "title": "Login", "unit": "one endpoint or form", "tasks": [
            {"key": "form", "title": "Login form", "tier": "junior", "body": "A form that posts.", "after": ["api"]},
            {"key": "api", "title": "Login API", "tier": "middle", "body": "POST /login.",
             "test_wishes": "An empty password."},
        ]}), encoding="utf-8")
        made = json.loads(self.run_echo("mattflow", "plan", str(plan)))
        self.assertEqual(made["tasks"], {"api": {"work": 1, "check": 2, "tests": 3},
                                         "form": {"work": 4, "check": 5, "tests": 6}})
        self.assertEqual((made["chain"], made["end"], made["merge"], made["post_merge"], made["land"]),
                         ("chain/login", 7, 8, 9, 10))
        self.assertEqual(made["release"], "python _echo/echo.py run tasks release 10")  # land: the chain's root
        self.assertNotIn("slow", made)  # no tests-slow task: the chain's end depends on every tests task
        got = {t: self.task(t) for t in range(1, 11)}  # each read once: a CLI call each
        self.assertEqual([got[t]["deps"] for t in (2, 3, 4, 7, 8, 9, 10)],  # work, its check, then its tests
                         [[1], [2], [3], [3, 6], [7], [8], [9]])
        self.assertEqual([got[t]["fields"]["check"] for t in (1, 3, 4, 6)], [2, 2, 5, 5])
        self.assertEqual((got[8]["type"], got[8]["fields"]["tier"]), ("merge-dev", "senior"))
        self.assertEqual([got[t]["type"] for t in (9, 10)], ["post-merge-tests", "land"])
        self.assertEqual([{k: got[t]["fields"].get(k) for k in ("merge", "tier", "agent", "model")} for t in (9, 10)],
                         [{"merge": 8, "tier": None, "agent": None, "model": None}] * 2)  # no model: own_model
        self.assertEqual({k: got[8]["fields"][k] for k in ("post_merge", "land")}, {"post_merge": 9, "land": 10})
        self.assertEqual(got[2]["fields"]["ttl"], "5m")
        self.assertEqual([got[t]["fields"]["tier"] for t in (1, 2, 4, 5, 7)],
                         ["middle", "middle", "junior", "middle", "middle"])  # a check: its work's tier, not below middle
        self.assertEqual([k for k in ("tier", "agent", "model") if k in got[3]["fields"]],
                         [])  # the tests task brings its own model: no faked fields
        for t in (1, 4, 7):  # the unit goes into each work task and the chain's end
            self.assertEqual([x["text"] for x in got[t]["sections"] if x["name"] == "unit"],
                             ["one endpoint or form"])
        self.assertEqual([got[t]["type"] for t in (2, 5)], ["owner-check", "owner-check"])
        self.run_echo("tasks", "release", "10")
        self.assertEqual([self.task(t)["exclusive"]["keys"] for t in (8, 9, 10)],  # out of draft: they claim
                         [["dev"]] * 3)  # tasks.d: one merge into dev at a time
        log = self.run_echo("runner", "start", "--once")

        got = {t: self.task(t) for t in range(1, 11)}
        statuses = {t: got[t]["status"] for t in got}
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
        self.assertIn("Do not run the tests", calls[0]["prompt"])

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
        self.assertIn("--delete-branch", chain_into_dev)  # and the chain's branch goes
        self.assertEqual(chain_into_dev[chain_into_dev.index("--body") + 1],
                         "Merged by the script, no agent:\nno conflicts")  # merge-dev's result in the merge commit
        self.assertEqual([a for a in merges[0][3:] + merges[1][3:] if a.startswith("--")],
                         ["--merge", "--delete-branch"] * 2)  # a work PR: no head to match, no body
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
    """main as the dev branch: a check of the old type human-check, from before the upgrade; the sync."""

    def test_sync_with_main_as_dev(self):  # MattFlowSyncTests' with develop; dev is the main branch here
        MattFlowSyncTests.test_sync_pulls_dev_into_the_chain_and_its_tasks_in_progress(self)

    def test_a_human_check_from_before_is_retyped_and_still_finishes(self):
        # the project's state before the upgrade: the check has the old type and the work its old section; then the
        # steps of migrations/unreleased/task-42.md: retype, move the section, and the runner runs the chain to the end
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "login", "title": "Login", "unit": "one endpoint", "tasks": [
            {"key": "api", "title": "Login API", "tier": "middle", "body": "POST /login.",
             "test_wishes": "An empty password."}]}),
            encoding="utf-8")
        made = json.loads(self.run_echo("mattflow", "plan", str(plan)))
        check, work = made["tasks"]["api"]["check"], made["tasks"]["api"]["work"]
        self.run_echo("tasks", "edit", str(check), "--type", "human-check")
        self.run_echo("tasks", "section", str(work), "human check", "I'd rather name the handler login.")
        self.run_echo("tasks", "edit", str(check), "--type", "owner-check")
        self.run_echo("tasks", "section", str(work), "owner notes", "I'd rather name the handler login.")
        self.run_echo("tasks", "section", str(work), "human check", "--remove")
        self.run_echo("tasks", "release", str(made["end"]))
        self.run_echo("runner", "start", "--once")

        self.assertEqual({t: self.task(t)["status"] for t in range(1, made["end"] + 1)},
                         dict.fromkeys(range(1, made["end"] + 1), "done"))
        self.assertEqual(self.task(check)["type"], "owner-check")
        names = [s["name"] for s in self.task(work)["sections"]]
        self.assertNotIn("owner notes", names)  # an answer of before matt-flow 39: it went with the new one
        self.assertNotIn("human check", names)
        calls = [json.loads(l) for l in self.agent_log.read_text(encoding="utf-8").splitlines()]
        self.assertIn(check, {c["task"] for c in calls if c["type"] == "owner-check"})  # ran as the owner check
        self.assertEqual(json.loads((self.tmp / "gh.json").read_text(encoding="utf-8"))["task/1"]["state"], "MERGED")


class MattFlowSyncTests(EndToEnd):
    """tasks chain sync: dev into the chain and into its tasks' branches."""
    DEV = "develop"

    def test_sync_pulls_dev_into_the_chain_and_its_tasks_in_progress(self):
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "login", "unit": "u", "tasks": [{"key": "api", "title": "Login API",
                                                                         "tier": "middle", "body": "x"}]}),
                        encoding="utf-8")
        self.run_echo("mattflow", "plan", str(plan))  # work 1, tests 2, check 3, end 4, merge 5, post 6, land 7
        self.run_echo("tasks", "release", "5")
        mine = Path(self.step("prepare", 1)["cwd"])  # task 1 in progress: its slot on task/1
        (mine / "shared.txt").write_text("task\n", encoding="utf-8")
        git(mine, "add", "shared.txt")
        git(mine, "commit", "-q", "-m", "work")
        self.push_to("chain/login", "_echo/note.txt", "the chain changes the installed copy\n")
        self.push_to(self.DEV, "shared.txt", "dev\n")  # dev moves on, against the task's change

        self.runner_running(1, True)  # a step of the chain still runs: the sync waits for it
        self.assertIn("suspended for sync #8", self.run_echo("tasks", "chain", "1", "sync"))
        self.assertEqual(self.task(1)["suspended"], [5])
        self.assertEqual(self.step("prepare", 8), {"wait": "chain #5: #1 still running its step"})
        self.runner_running(1, False)
        prep = self.step("prepare", 8)  # the script: the chain's branch merges, task/1 conflicts in shared.txt
        cwd = Path(prep["cwd"])
        self.assertEqual(prep["agent"], "script")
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
        self.assertIn("the chain changes _echo/: `python _echo/echo.py bundle upgrade`", prep["input"])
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
        self.assertEqual(show("chain/login:_echo/note.txt"), "the chain changes the installed copy\n")
        self.assertEqual(show("task/1:shared.txt"), "task\ndev\n")
        worktrees = subprocess.run(["git", "-C", str(self.repo), "worktree", "list", "--porcelain"],
                                   capture_output=True, text=True).stdout
        self.assertNotIn("refs/heads/chain/login", worktrees)  # the slot the sync reserved is free again
        self.assertIn("refs/heads/task/1", worktrees)  # the task's stays for its agent
        note = next(s["text"] for s in self.task(1)["sections"] if s["name"] == "dev merged")  # its agent is told
        self.assertIn(f"Sync #9 merged dev (origin/{self.DEV}) into your branch task/1", note)

    def test_sync_without_a_free_slot_skips_and_reports_what_it_cannot_merge(self):
        cfg_path = self.repo / "_echo/config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["slots"], cfg["branches"] = 1, {"dev": "develop"}
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        git(self.repo, "commit", "-q", "-am", "one slot, a dev branch")
        if self.DEV == "main":  # else develop is there already
            git(self.clone, "push", "-q", "origin", "origin/main:refs/heads/develop")
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "login", "unit": "u", "tasks": [
            {"key": "a", "title": "A", "tier": "middle", "body": "x"}, {"key": "b", "title": "B", "tier": "middle", "body": "x"}]}),
                        encoding="utf-8")
        self.run_echo("mattflow", "plan", str(plan))  # work 1 and 4, end 7, merge 8, post 9, land 10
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
        runner = self.repo / "_echo/scripts/runner.py"
        runner.rename(runner.with_suffix(".off"))  # the runner's status cannot be read: the sync must not go on
        self.assertIn("runner status unreadable", self.step("prepare", 11)["wait"])
        runner.with_suffix(".off").rename(runner)
        self.assertIn("chain/login has diverged from origin/chain/login", self.step("prepare", 11, fails=True))
        git(self.repo, "branch", "-f", "chain/login", "origin/chain/login")  # settled by hand
        prep = self.step("prepare", 11)
        cwd = Path(prep["cwd"])
        self.assertEqual(cwd.resolve(), (self.tmp / "repo.sync" / "11").resolve())  # all slots taken: a worktree beside the project
        self.assertEqual(prep["agent"], "script")  # the chain's branch merged clean, the rest skipped: no agent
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
        cfg_path = self.repo / "_echo/config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["slots"] = 1
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        git(self.repo, "commit", "-q", "-am", "one slot")
        self.plan_one()
        self.step("prepare", 1)  # takes the one slot
        self.run_echo("tasks", "chain", "1", "sync")
        first = Path(self.step("prepare", 8)["cwd"])
        self.assertEqual(first.resolve(), (self.tmp / "repo.sync" / "8").resolve())
        self.run_echo("tasks", "move", "8", "dropped", "--reason", "given up")  # its folder still holds chain/login
        self.run_echo("tasks", "chain", "1", "resume")
        self.run_echo("tasks", "chain", "1", "sync")
        second = Path(self.step("prepare", 9)["cwd"])
        self.assertFalse(first.exists())  # freed before the next sync looked for the chain's folder
        self.assertEqual(second.resolve(), (self.tmp / "repo.sync" / "9").resolve())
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
        self.assertEqual((prep["agent"], self.task(8)["fields"]["dev"]), ("script", self.DEV))
        self.script_turn(8)
        self.assertEqual((self.task(8)["status"], self.task(1)["suspended"]), ("done", []))
        files = subprocess.run(["git", "-C", str(self.repo), "ls-tree", "--name-only", "chain/login"],
                               capture_output=True, text=True).stdout.split()
        self.assertIn("dev.txt", files)


# Tests are lines `ID TAG ...` in *.fake files; ids in FAKE_FAIL always fail, the id in the file FAKE_FAIL_ONCE once;
# FAKE_SLEEP=id=N,... sleeps that long on them (not in a call that also runs FAKE_AWAKE); each reports the seconds
# of SECONDS (its measured speed). A `group=G` word is the test's group; FAKE_GROUP_SECONDS=G=N,... is the wall time
# of G.
FAKE_ADAPTER = """import json, os, subprocess, sys, time
from pathlib import Path
files = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.fake"],
                       capture_output=True, text=True).stdout.split()
if sys.argv[1] == "list":
    items = []
    for f in files:
        for line in Path(f).read_text().splitlines():
            if line.strip():
                tid, *words = line.split()
                tags = [w for w in words if not w.startswith("group=")]
                group = next((w[6:] for w in words if w.startswith("group=")), None)
                items.append({"id": tid, "file": f, "tags": tags, **({"group": group} if group else {})})
    print(json.dumps(items))
else:
    ids = Path(sys.argv[2]).read_text().split()
    with open(os.environ["FAKE_RUN_LOG"], "a") as f:
        f.write(" ".join(ids) + "\\n")
    for x in os.environ.get("FAKE_SLEEP", "").split(","):
        if x and x.split("=")[0] in ids and os.environ.get("FAKE_AWAKE") not in ids:
            time.sleep(float(x.split("=")[1]))
    fail = os.environ.get("FAKE_FAIL", "").split(",")
    once = Path(os.environ["FAKE_FAIL_ONCE"])
    if once.exists() and once.read_text().strip() in ids:
        fail.append(once.read_text().strip())
        once.unlink()
    walls = dict(x.split("=") for x in os.environ.get("FAKE_GROUP_SECONDS", "").split(",") if x)
    group_of = {}
    for f in files:
        for line in Path(f).read_text().splitlines():
            tid, *words = line.split() or [""]
            group_of[tid] = next((w[6:] for w in words if w.startswith("group=")), None)
    report = {i: {"result": "failed" if i in fail else "passed", "seconds": SECONDS.get(i, 0.1)} for i in ids}
    ran = {group_of.get(i) for i in ids} & set(walls)
    if ran:
        report["$groups"] = {g: {"seconds": float(walls[g])} for g in ran}
    Path(sys.argv[3]).write_text(json.dumps(report))
"""
SECONDS = {"b1": 0.1, "t1": 0.1, "z1": 2.0, "s1": 10.0, "v1": 100.0}  # fast, fast, medium, slow, very-slow
FAKE_ADAPTER = FAKE_ADAPTER.replace("from pathlib import Path\n", f"from pathlib import Path\nSECONDS = {SECONDS!r}\n",
                                    1)


def seed_runs(repo: Path, *ids: str) -> None:
    """Earlier runs of these tests in the clone's journal: their measured speed (speeds are never tagged)."""
    runs = repo / ".git/echo-tests/runs.jsonl"
    runs.parent.mkdir(parents=True, exist_ok=True)
    with runs.open("a", encoding="utf-8") as f:
        for i in ids:
            f.write(json.dumps({"test": f"fake:{i}", "commit": "seed", "result": "passed", "seconds": SECONDS[i],
                                "load": None, "multiplier": 1.0}) + "\n")


def load_flow():
    """mattflow.py from the bundle's sources, with the scripts of the bundles it imports (pr, tasks)."""
    scripts = [str(SOURCE / f"bundles/{b}/files/scripts") for b in ("pr", "tasks")]
    sys.path[:0] = scripts
    try:
        spec = importlib.util.spec_from_file_location(
            "mattflow_unit", SOURCE / "bundles/matt-flow/files/scripts/mattflow.py")
        flow = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(flow)
    finally:
        for d in scripts:
            sys.path.remove(d)
    return flow


class GroupNoteTests(unittest.TestCase):
    """The note about the work's groups: numbers when there are, none (and no stale note) when there are not."""

    def setUp(self):
        self.flow = load_flow()
        self.asked, self.calls, self.sections = [], [], []
        self.answer = types.SimpleNamespace(returncode=0, stdout="", stderr="")
        self.flow.echo = lambda *a, **k: self.asked.append((a, k)) or self.answer
        self.flow.tasks = self.tasks

    def tasks(self, *a):
        self.calls.append(a)
        return {"sections": [{"name": n} for n in self.sections]} if a[0] == "show" else None

    def note(self):
        self.flow.group_note({"id": 7}, Path("slot"), "origin/chain/x")

    def test_the_numbers_of_the_work_s_own_groups_become_a_note(self):
        self.answer.stdout = "fake:g1: 3.0s wall, 1.0s in its 2 tests, 2.0s overhead\n"
        self.note()
        (args, kwargs), = self.asked
        self.assertEqual(args, ("tests", "groups", "--task"))  # the groups of the work's own tests only
        self.assertEqual((kwargs["cwd"], kwargs["env"]), (Path("slot"), {"ECHO_PR_BASE": "origin/chain/x"}))
        (call,) = self.calls
        self.assertEqual(call[:3], ("section", "7", "group cost"))
        self.assertIn("A note, not a failure", call[3])
        self.assertTrue(call[3].endswith("fake:g1: 3.0s wall, 1.0s in its 2 tests, 2.0s overhead"))

    def test_no_numbers_no_note_and_no_error(self):
        self.note()  # an adapter without group times: the command prints nothing
        self.answer.returncode = 1  # an older tests bundle: no such command
        self.note()
        self.assertEqual([c for c in self.calls if c[0] == "section"], [])  # it only looked for a stale note

    def test_a_note_of_an_earlier_round_goes_when_the_numbers_do(self):
        self.sections = ["group cost", "other"]
        self.note()
        self.assertEqual(self.calls, [("show", "7"), ("section", "7", "group cost", "--remove")])


class TestsStepTests(unittest.TestCase):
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
        self.flow.has_tests = lambda: True
        self.flow.config = lambda: {}
        self.flow.chain_base = lambda cwd, chain: f"origin/{chain}"
        self.flow.group_note = lambda *a: None
        self.flow.suite = lambda cwd, *select, **kw: self.suites.append((select, kw)) or (self.codes.pop(0), "out")
        self.flow.back_to_work = lambda task, work, check, changes, failed: self.backs.append((changes, failed))
        self.flow.open_pr = lambda *a, **k: self.prs.append(a) and None
        self.flow.accept = lambda work: self.accepted.append(work["id"])
        self.flow.bring_chain = lambda work, cwd: self.merge_note
        self.flow.chain_moved = lambda work, cwd: self.moved
        self.flow.slot_for = lambda name, branch, base: Path("slot")
        self.merge_note, self.moved = "", False

    def step(self, *codes: int) -> None:
        self.codes = list(codes)
        self.flow.run_tests(8)

    def test_own_tests_then_fast_then_the_pr_merged(self):
        self.step(0, 0)
        self.assertEqual(self.suites, [
            (("--task",), {"base": "origin/chain/x", "budget": 300.0, "never": ()}),  # every speed, its own
            (("--not", "slow", "--not", "very-slow"),  # FAST: the rest; nothing added by the files it edited
             {"base": "origin/chain/x", "budget": 300.0, "never": (), "whole": True})])
        self.assertEqual((self.backs, len(self.prs), self.accepted), ([], 1, [7]))

    def test_own_tests_over_the_budget_go_back_to_the_agent_and_fast_waits(self):
        self.step(self.flow.OVER)
        self.assertEqual(len(self.suites), 1)
        ((changes, failed),) = self.backs
        self.assertEqual(changes, "")
        self.assertIn("The tests of your task took over 300s of clean time together (wall time less what the machine's load took) and were killed. Make them faster", failed)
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
        self.assertEqual(self.suites[1], (("--id", "fake:b1", "--id", "fake:b2"), {"budget": 180.0, "whole": True}))
        self.assertEqual(self.backs, [])

    def test_other_tests_red_go_to_an_arc_task_with_the_arc_bundle(self):
        """Not the work's own tests: ARC checks them on the commit the work started from; without the bundle: red."""
        arcs = []
        self.flow.to_arc = lambda task, work, cwd, base, ids, out: arcs.append((task["id"], base, ids, out))
        outs = ["", "x\nfailed: fake:b2\ntoo-slow: fake:b1 (6.0s > 5s)\nfailed: fake:b2\nnote: too-slow is ...\n"
                    "2 passed or skipped, 2 failed or not run", "too-slow: fake:b1 (6.1s > 5s)\n0 passed, 1 failed"]
        self.flow.suite = lambda cwd, *select, **kw: self.suites.append((select, kw)) or (self.codes.pop(0), outs.pop(0))
        self.flow.arc_on = lambda: True
        self.step(0, 1, 1)
        self.assertEqual(self.suites[2][0], ("--id", "fake:b1"))  # too-slow: again alone first
        self.assertEqual([(t, b, i) for t, b, i, _ in arcs], [(8, "origin/chain/x", ["fake:b1", "fake:b2"])])
        self.assertEqual((self.backs, self.prs), ([], []))
        self.flow.arc_on = lambda: False
        outs[:] = ["", "failed: fake:b2"]
        self.step(0, 1)
        ((_, failed),) = self.backs
        self.assertIn("other tests of the project fail now", failed)
        self.assertEqual(len(arcs), 1)

    def test_other_tests_too_slow_that_pass_alone_are_not_bad(self):
        """One run over its limit can be the load's: each runs again alone; passed alone, nothing goes to ARC."""
        arcs = []
        self.flow.to_arc = lambda *a: arcs.append(a)
        outs = ["", "too-slow: fake:b1 (6.0s > 5s)\ntoo-slow: over the limit of the speed ...\n"
                    "3 passed or skipped, 1 failed or not run", "1 passed or skipped, 0 failed or not run"]
        self.flow.suite = lambda cwd, *select, **kw: self.suites.append((select, kw)) or (self.codes.pop(0), outs.pop(0))
        self.flow.arc_on = lambda: True
        self.step(0, 1, 0)
        self.assertEqual([s for s, _ in self.suites[2:]], [("--id", "fake:b1")])  # `over` is no test
        self.assertEqual((arcs, self.backs, len(self.prs), self.accepted), ([], [], 1, [7]))

    def test_a_work_given_tests_runs_only_its_own(self):
        """A chain that fixes given tests (perma red): those and its new ones, no project's tests."""
        self.work["fields"]["repair_tests"] = ["fake:b1"]
        self.step(0)
        self.assertEqual(self.suites, [(("--task",), {"base": "origin/chain/x", "budget": 300.0, "never": ()})])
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


class BringChainTests(unittest.TestCase):
    """The chain's branch merged into a work's branch before its tests, in a real folder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.repo = repo = Path(tmp.name).resolve()
        git(repo, "init", "-q", "-b", "chain/x")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
            git(repo, "config", k, v)
        self.commit("echo.py", "def run():\n    return Project(root)\n")
        git(repo, "switch", "-q", "-c", "task/7")
        self.flow = f = load_flow()
        f.config = lambda: {}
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


class AnswerTests(unittest.TestCase):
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
        self.assertTrue(text.startswith("The owner check of your work found nothing to change."))
        self.assertNotIn("Rework", text)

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

    def test_too_many_red_rounds_block_the_tests_task(self):
        task = {"id": 8, "status": "work", "fields": {"rounds": self.flow.MAX_TEST_ROUNDS - 1}}
        self.flow.back_to_work(task, {"id": 7, "sections": [], "fields": {}}, {"id": 9, "fields": {}}, "", "red")
        self.assertEqual(self.calls[-1][:3], ("move", "8", "blocked"))
        self.assertNotIn(("move", "7", "repeat"), self.calls)

    def test_a_chain_of_the_old_shape_is_refused_with_the_command_that_turns_it_round(self):
        with self.assertRaises(self.flow.FlowError) as e:
            self.flow.check_of({"id": 8}, {"id": 7, "fields": {}})
        self.assertIn("python _echo/echo.py run mattflow reshape", str(e.exception))


class ArcStepTests(unittest.TestCase):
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

    def tasks(self, *a):
        self.calls.append(a)
        if a[0] == "show":
            return self.shown[int(a[1])]
        if a[0] == "spawn":
            return {"id": 30 if a[1] == "8" else 31}
        return None

    def test_the_tests_task_hands_the_failures_to_an_arc_task_in_its_place(self):
        self.flow.to_arc(self.shown[8], self.shown[7], Path("slot7"), "origin/chain/x", ["fake:b1"], "out")
        self.assertIn(("merge-base", "HEAD", "origin/chain/x"), self.gits)
        spawn = next(c for c in self.calls if c[0] == "spawn")
        self.assertEqual(spawn[1:5], ("8", "ARC: other tests of #7", "--type", "arc"))
        fields = dict(spawn[i + 1].split("=", 1) for i, x in enumerate(spawn) if x == "--field")
        self.assertEqual(json.loads(fields["tests"]), ["fake:b1"])
        self.assertEqual(fields["commit"], "c1ea2c0mmit")
        self.assertEqual(json.loads(fields["callback"]), ["scripts/mattflow.py", "arc-result"])
        self.assertEqual(json.loads(fields["data"]), {"work": 7, "tests_task": 8, "out": "out"})
        self.assertIn("--label", spawn)
        self.assertEqual(self.calls[-1], ("move", "8", "done"))

    def result(self, **results) -> str:
        arc = {"id": 30, "fields": {"data": {"work": 7, "tests_task": 8, "out": "the run's tail"}}}
        req = {"commit": "c1ea2c0mmit", "tests": list(results), "results": results}
        return self.flow.arc_result({"task": arc, "request": req})

    def test_passed_before_the_change_goes_back_to_the_work_failed_before_is_perma_red(self):
        said = self.result(**{"fake:b1": "passed", "fake:b2": "failed"})
        (args, kw), = self.echoes
        self.assertEqual(args[:4], ("tests", "perma", "add", "fake:b2"))
        self.assertIn("before the change of #7 (ARC #30)", args[-1])
        self.assertEqual(kw["cwd"], Path("slot7"))
        self.assertEqual(self.gits[0], ("add", "_echo/tests/perma_red.json"))
        self.assertEqual(self.gits[1][:3], ("commit", "-q", "-m"))
        back = [c for c in self.calls if c[:3] == ("section", "7", "answer")]
        self.assertIn("The owner check of your work found nothing to change.", back[0][3])
        self.assertIn("pass without it", back[0][3])
        self.assertIn("fake:b1", back[0][3])
        self.assertNotIn("fake:b2", back[0][3])  # perma red: never the agent's
        self.assertIn(("move", "7", "repeat"), self.calls)
        self.assertIn(("move", "9", "open"), self.calls)  # the check reviews the changed work first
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

    def test_a_tests_task_waits_while_its_work_is_back_with_the_agent(self):
        self.shown[7]["status"] = "repeat"
        self.assertEqual(self.flow.prepare_tests({"task": self.shown[8]}), {"wait": "the work #7 is repeat"})
        self.shown[7]["status"] = "done"
        self.assertEqual(self.flow.prepare_tests({"task": self.shown[8]})["agent"], "script")


class MattFlowLocalChainTests(unittest.TestCase):
    """No origin: the chain's branch is made from the dev branch, not from what the main checkout has checked out."""

    def test_chain_branch_starts_from_the_dev_branch(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name).resolve() / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
            git(repo, "config", k, v)
        install(SOURCE, repo, ["matt-flow"])
        (repo / "_echo/config.json").write_text('{"branches": {"dev": "develop"}}', encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "echo")
        git(repo, "switch", "-q", "-c", "develop")
        (repo / "dev-only.txt").write_text("x\n", encoding="utf-8")
        git(repo, "add", "dev-only.txt")
        git(repo, "commit", "-q", "-m", "dev")
        git(repo, "switch", "-q", "-c", "elsewhere", "main")  # checked out: neither main nor develop
        code = "import mattflow; mattflow.ensure_chain('chain/x')"
        r = subprocess.run([sys.executable, "-c", code], cwd=repo / "_echo/scripts", capture_output=True, text=True,
                           env={**os.environ, "ECHO_ROOT": str(repo), "PYTHONPATH": "."}, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        tip = lambda b: subprocess.run(["git", "-C", str(repo), "rev-parse", b], capture_output=True, text=True).stdout
        self.assertEqual(tip("chain/x"), tip("develop"))


class TestsBundleEndToEnd(EndToEnd):
    """EndToEnd with the tests bundle and a fake test adapter. No tests of its own."""

    @classmethod
    def make_template(cls, tmp: Path) -> None:
        super().make_template(tmp)
        repo = tmp / "repo"
        install(SOURCE, repo, ["tests"])
        keep_guards(repo)
        adapters = repo / "echo-adapters"
        adapters.mkdir(exist_ok=True)
        (adapters / "fake.py").write_text(FAKE_ADAPTER, encoding="utf-8")
        (repo / "base.fake").write_text("b1\ns1\n", encoding="utf-8")
        seed_runs(repo, "b1", "s1")
        config = repo / "_echo/config.json"
        cfg = json.loads(config.read_text(encoding="utf-8"))
        cfg["tests"] = {"parallel": 0}  # one folder: the run log in a fixed order
        config.write_text(json.dumps(cfg), encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "--no-verify", "-m", "tests")
        git(repo, "push", "-q", "--no-verify", "origin", "main")

    def setUp(self):
        super().setUp()
        self.run_log = self.tmp / "runs.log"
        (self.tmp / "once").write_text("t1", encoding="utf-8")

    def env(self) -> dict:
        # ECHO_PR_BASE: what a pipeline that runs these tests has around them; every --task names its own base
        return {**super().env(), "FAKE_RUN_LOG": str(self.run_log), "FAKE_FAIL": "s1",
                "FAKE_FAIL_ONCE": str(self.tmp / "once"), "FAKE_GROUP_SECONDS": "g1=3",
                "ECHO_PR_BASE": "origin/no-such-branch", **getattr(self, "extra_env", {})}

    def merge_chain(self) -> str:
        """Plans the one-task chain t (merge-dev 5, post-merge-tests 6, land 7), releases it and runs it all; a test on main that runs nowhere in
        the chain (fake:old, at 1) shows the decay. -> the runner's log."""
        (self.tmp / "once").unlink()
        actuality = self.repo / ".git/echo-tests/actuality.json"
        actuality.write_text(json.dumps({"main": {"tests": {"fake:old": 1.0}, "ran": []}}), encoding="utf-8")
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "t", "unit": "u", "tasks": [{"key": "a", "title": "Tested", "tier": "middle",
                                                                    "body": "x"}]}),
                        encoding="utf-8")
        made = json.loads(self.run_echo("mattflow", "plan", str(plan)))
        self.assertEqual((made["merge"], made["post_merge"], made["land"]), (5, 6, 7))
        self.run_echo("tasks", "release", "7")
        log = self.run_echo("runner", "start", "--once")
        self.assertEqual({t: self.task(t)["status"] for t in range(1, 8)}, dict.fromkeys(range(1, 8), "done"), log)
        self.assertEqual(json.loads((self.tmp / "gh.json").read_text(encoding="utf-8"))["chain/t"]["state"], "MERGED")
        dev = subprocess.run(["git", "-C", str(self.origin), "rev-parse", "main"], capture_output=True,
                             text=True).stdout.strip()
        # the event once, with the chain and dev's commit after the merge
        self.assertEqual((self.tmp / "merged.log").read_text(encoding="utf-8").splitlines(), [f"chain/t {dev}"])
        self.actuality = json.loads(actuality.read_text(encoding="utf-8"))
        return log

    def merge_calls(self) -> list[dict]:
        return [c for c in map(json.loads, self.agent_log.read_text(encoding="utf-8").splitlines())
                if c["type"] == "merge-dev"]


class MattFlowTestsTests(TestsBundleEndToEnd):
    """The tests run as tasks in the chain, never in the agents' sessions."""

    def test_tests_run_as_tasks(self):
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "t", "unit": "u", "tasks": [{"key": "a", "title": "Tested", "tier": "middle",
                                                                    "body": "x"}]}),
                        encoding="utf-8")
        made = json.loads(self.run_echo("mattflow", "plan", str(plan)))
        self.assertEqual((made["tasks"]["a"], made["end"]), ({"work": 1, "check": 2, "tests": 3}, 4))
        self.run_echo("tasks", "release", "4")
        log = self.run_echo("runner", "start", "--once")

        self.assertEqual({t: self.task(t)["status"] for t in range(1, 5)}, dict.fromkeys(range(1, 5), "done"), log)
        calls = [json.loads(l) for l in self.agent_log.read_text(encoding="utf-8").splitlines()]
        # the check (2), then the tests (3): red, back to the same session; the check again, the tests green
        self.assertEqual([(c["task"], c["resume"]) for c in calls],
                         [(1, False), (2, False), (1, True), (2, False), (4, False)])
        self.assertIn("found nothing to change", calls[2]["prompt"])
        self.assertIn("The tests of your task fail", calls[2]["prompt"])
        self.assertIn("t1", calls[2]["prompt"])
        self.assertIn("(fast and medium) run, within 600s", calls[4]["prompt"])
        self.assertNotIn("slow tests", calls[4]["prompt"])
        # the task's tests twice (red, green; its very-slow one too), the project's but slow once; at the chain's
        # end its tests but slow and very-slow (t1: passed on the same code, not run again), then the filler: the
        # tests left but very-slow, shuffled, in one call; s1 failed there and ran again alone
        runs = self.run_log.read_text(encoding="utf-8").split("\n")[:-1]
        self.assertEqual(runs[:3], ["t1 v1", "t1 v1", "b1"])
        self.assertEqual((sorted(runs[3].split()), runs[4:]), (["b1", "s1"], ["s1"]))
        end = self.task(4)
        head = subprocess.run(["git", "-C", str(self.origin), "rev-parse", "chain/t"], capture_output=True,
                              text=True).stdout.strip()
        (draft,) = [t for t in json.loads(self.run_echo("tasks", "list", "--json")) if t["id"] > 7]  # past the chain's land
        self.assertEqual((draft["title"], draft["status"]), ("fix test fake:s1: it fails", "draft"))
        draft = self.task(draft["id"])
        self.assertEqual((draft["fields"]["tier"], sorted(draft["labels"])), ("middle", ["chain:t", "tests"]))
        # the chain's label only: no dependency either way, so the chain ended without it and it stays a draft
        self.assertEqual((draft["deps"], draft["dependents"], draft["status"]), ([], [], "draft"))
        self.assertIn(f"at commit {head}", next(s["text"] for s in draft["sections"] if s["name"] == "description"))
        filler = next(s["text"] for s in end["sections"] if s["name"] == "filler")
        self.assertIn(f"failed: fake:s1: draft task #{draft['id']}", filler)
        self.assertEqual(end["fields"]["filled"], head)
        self.assertEqual(self.task(3)["fields"]["rounds"], 1)
        self.assertEqual([s for s in ("tests", "answer") if s in [x["name"] for x in self.task(1)["sections"]]], [])
        note = next(s["text"] for s in self.task(1)["sections"] if s["name"] == "group cost")  # a note, no red
        self.assertIn("A note, not a failure", note)
        self.assertIn("fake:g1: 3.0s wall, 0.1s in its 1 test, 2.9s overhead", note)
        self.assertNotIn("fake:b1", note)  # only the groups of the work's own tests
        gh = [json.loads(l) for l in self.gh_log.read_text(encoding="utf-8").splitlines()]
        creates = [(a[a.index("--head") + 1], a[a.index("--base") + 1]) for a in gh if a[:2] == ["pr", "create"]]
        self.assertEqual(creates, [("task/1", "chain/t"), ("chain/t", "main")])
        self.assertEqual(json.loads(self.run_echo("problems", "list", "--json")), [])


class MattFlowTestsBudgetTests(TestsBundleEndToEnd):
    """The project's tests over the budget; a chain planned before, with a tests-slow task."""

    def test_project_tests_over_the_budget_the_agent_picks(self):
        (self.tmp / "once").unlink()
        (self.repo / "base.fake").write_text("b1\nz1\ns1\n", encoding="utf-8")
        seed_runs(self.repo, "z1")
        config = self.repo / "_echo/config.json"
        cfg = json.loads(config.read_text(encoding="utf-8"))
        cfg["mattflow"].update(budget=4, budget_pick=60)
        config.write_text(json.dumps(cfg), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "budget")
        git(self.repo, "push", "-q", "origin", "main")
        # z1 sleeps in the project's tests (no slow s1 there), not in the hand-in's filler (with s1): no timing
        self.extra_env = {"FAKE_SLEEP": "z1=30", "FAKE_AWAKE": "s1", "FAKE_FAIL": ""}
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "t", "unit": "u", "tasks": [{"key": "a", "title": "Tested", "tier": "middle",
                                                                    "body": "x"}]}),
                        encoding="utf-8")
        self.run_echo("mattflow", "plan", str(plan))
        self.run_echo("tasks", "release", "4")
        log = self.run_echo("runner", "start", "--once")

        self.assertEqual({t: self.task(t)["status"] for t in range(1, 5)}, dict.fromkeys(range(1, 5), "done"), log)
        calls = [json.loads(l) for l in self.agent_log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(c["task"], c["resume"]) for c in calls],
                         [(1, False), (2, False), (1, True), (2, False), (4, False)])
        self.assertIn("took over 4s of clean time and were killed; that is not your fault", calls[2]["prompt"])
        self.assertEqual(self.task(1)["fields"]["tests_pick"], ["fake:b1"])
        self.assertNotIn("pick tests", [s["name"] for s in self.task(1)["sections"]])
        # the task's tests; the project's (killed in z1); the picked one; the chain's filler (z1 awake there)
        runs = self.run_log.read_text(encoding="utf-8").split("\n")[:-1]
        self.assertEqual(runs[:3], ["t1 v1", "b1 z1", "b1"])
        self.assertEqual((sorted(runs[3].split()), runs[4:]), (["b1", "s1", "z1"], []))
        self.assertIn("nothing to fix", next(s["text"] for s in self.task(4)["sections"] if s["name"] == "filler"))
        self.assertEqual([t["id"] for t in json.loads(self.run_echo("tasks", "list", "--json"))], [1, 2, 3, 4, 5, 6, 7])

    def test_a_chain_planned_with_its_slow_tests_task_still_ends(self):
        (self.tmp / "once").unlink()
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "t", "unit": "u", "tasks": [{"key": "a", "title": "Tested", "tier": "middle",
                                                                    "body": "x"}]}),
                        encoding="utf-8")
        self.run_echo("mattflow", "plan", str(plan))
        # as the plan made it before: a tests-slow task after the owner check, the chain's end after it
        slow = json.loads(self.run_echo("tasks", "add", "Slow tests: t", "--type", "tests-slow", "--label", "chain:t",
                                        "--field", "chain=chain/t", "--dep", "3", "--json"))["id"]
        self.run_echo("tasks", "dep", "4", str(slow))
        self.run_echo("tasks", "release", "4")
        log = self.run_echo("runner", "start", "--once")

        self.assertEqual({t: self.task(t)["status"] for t in (1, 2, 3, 4, slow)}, dict.fromkeys((1, 2, 3, 4, slow),
                                                                                             "done"), log)
        end = [json.loads(l) for l in self.agent_log.read_text(encoding="utf-8").splitlines()][-1]
        self.assertEqual(end["task"], 4)
        self.assertIn("failures of the slow tests of this chain are in `slow tests` below", end["prompt"])
        self.assertIn("fake:s1", end["prompt"])
        gh = [json.loads(l) for l in self.gh_log.read_text(encoding="utf-8").splitlines()]
        self.assertIn(["chain/t", "main"], [[a[a.index("--head") + 1], a[a.index("--base") + 1]] for a in gh
                                            if a[:2] == ["pr", "create"]])


class MattFlowMergeDevTestsTests(TestsBundleEndToEnd):
    """The chain into dev with the tests bundle: the decay, the tests after a conflicted merge."""

    def test_a_clean_merge_into_dev_decays_a_tenth_and_fires_once(self):
        self.extra_env = {"FAKE_FAIL": ""}
        self.merge_chain()
        self.assertEqual(self.actuality["main"]["tests"]["fake:old"], 0.9)
        self.assertNotIn("chain/t", self.actuality)  # its runs handed in to main
        self.assertEqual(self.task(5)["fields"].get("conflicts"), None)
        self.assertEqual(self.merge_calls(), [])  # a clean merge: the script's, no agent
        self.assertEqual(self.task(5)["fields"]["mechanical"], "no conflicts")


class MattFlowConflictedMergeTests(TestsBundleEndToEnd):
    """The chain into dev with conflicts, with the tests bundle."""

    def test_a_conflicted_merge_is_resolved_its_tests_rerun_red_goes_back_and_decays_a_fifth(self):
        self.extra_env = {"FAKE_FAIL": "", "FAKE_DEV_CONFLICT": "1", "FAKE_RED_AFTER_MERGE": "1"}
        self.merge_chain()
        calls = self.merge_calls()
        self.assertEqual([(c["task"], c["resume"]) for c in calls], [(8, False), (8, True)])  # spawned by merge-dev 5
        self.assertEqual((self.task(8)["fields"]["spawned_by"], self.task(8)["status"]), (5, "done"))
        self.assertEqual(self.task(5)["fields"]["resolved_by"], 8)
        self.assertIn("Left to you:\n- chain/", calls[0]["prompt"])  # the merge plan
        self.assertIn("): task1.txt", calls[0]["prompt"])
        self.assertIn("with conflicts in:\n- task1.txt", calls[0]["prompt"])
        self.assertIn("The chain's tests fail", calls[1]["prompt"])  # red after the conflict: back to merge-dev
        self.assertIn("t1", calls[1]["prompt"])
        runs = self.run_log.read_text(encoding="utf-8").split("\n")[:-1]
        self.assertGreaterEqual([r.split() for r in runs].count(["t1"]), 2)  # on the merged code: red, then green
        self.assertEqual(self.task(5)["fields"]["conflicts"], True)
        self.assertEqual(self.task(6)["fields"]["test_rounds"], 1)  # the rounds are post-merge-tests' own
        self.assertNotIn("tests", [x["name"] for x in self.task(8)["sections"]])  # the note went once it passed
        self.assertEqual(self.actuality["main"]["tests"]["fake:old"], 0.8)
        merged = subprocess.run(["git", "-C", str(self.origin), "show", "main:task1.txt"], capture_output=True,
                                text=True).stdout
        self.assertEqual(merged.splitlines(), ["work", "dev's line"])  # neither side lost
        held = subprocess.run(["git", "-C", str(self.repo), "worktree", "list", "--porcelain"], capture_output=True,
                              text=True).stdout
        self.assertNotIn("refs/heads/chain/t", held)  # the merge slot is free after the handed-off merge


class MattFlowSyncTestsTests(TestsBundleEndToEnd):
    """The sync with the tests bundle: red goes back to the sync's agent."""

    def test_sync_red_goes_back_to_its_agent_and_a_chain_suspended_by_hand_stays_suspended(self):
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "t", "unit": "u", "tasks": [{"key": "a", "title": "Tested", "tier": "middle",
                                                                    "body": "x"}]}),
                        encoding="utf-8")
        self.run_echo("mattflow", "plan", str(plan))
        self.run_echo("tasks", "release", "5")
        self.run_echo("tasks", "chain", "5", "suspend")  # by hand, before the sync
        self.step("prepare", 1)  # task/1 and chain/t exist
        self.push_to("chain/t", "t.fake", "t1\n")  # the chain's test; it fails once (FAKE_FAIL_ONCE)
        self.push_to("main", "dev.txt", "dev\n")
        self.assertIn("stays suspended after it", self.run_echo("tasks", "chain", "5", "sync"))
        self.assertEqual(self.step("prepare", 8)["agent"], "script")  # both branches merge clean
        self.script_turn(8)
        sync = self.task(8)
        self.assertEqual(sync["status"], "repeat")  # red: back
        self.assertIn("t1", next(s["text"] for s in sync["sections"] if s["name"] == "tests"))
        self.assertEqual(self.task(1)["sync"], {"5": 8})
        self.step("prepare", 8)  # the script's merge came back: an agent's sync takes it
        self.script_turn(8)
        self.assertEqual((self.task(8)["status"], self.task(1)["sync"]), ("done", {"5": 9}))
        self.assertIn("## tests", self.step("prepare", 9)["input"])  # the note that came back goes with it
        self.hand_in(9)
        self.assertEqual(self.task(9)["status"], "done")
        self.assertEqual((self.task(1)["suspended"], self.task(1)["sync"]), ([5], {}))  # synced, still suspended
        self.assertEqual(self.run_log.read_text(encoding="utf-8").split("\n")[:-1], ["t1", "t1"])

    def test_sync_sends_back_only_what_it_turned_red_in_a_task_branch(self):
        self.extra_env = {"FAKE_FAIL": "s1,w1"}  # w1: the task's test of what it has not built yet
        self.plan_one()
        mine = Path(self.step("prepare", 1)["cwd"])
        (mine / "w.fake").write_text("w1\nw2\n", encoding="utf-8")
        git(mine, "add", "w.fake")
        git(mine, "commit", "-q", "-m", "work in progress")
        self.push_to("main", "dev.txt", "dev\n")
        self.run_echo("tasks", "chain", "1", "sync")
        self.assertEqual(self.step("prepare", 8)["agent"], "script")  # both merge clean
        self.assertEqual(self.task(8)["fields"]["sync_branches"][0]["red_before"], ["fake:w1"])
        self.extra_env = {"FAKE_FAIL": "s1,w1,w2"}  # the merge broke w2
        self.script_turn(8)
        self.assertEqual(self.task(8)["status"], "repeat")
        back = next(s["text"] for s in self.task(8)["sections"] if s["name"] == "tests")
        self.assertIn("fake:w2", back)
        self.assertIn("failing before the merge too, that task's unfinished work, not yours: fake:w1", back)
        self.step("prepare", 8)  # back to the script: an agent's sync (#9) takes it
        self.script_turn(8)
        self.extra_env = {"FAKE_FAIL": "s1,w1"}  # the sync's agent fixed w2; w1 is still the task's
        self.hand_in(9)
        self.assertEqual((self.task(9)["status"], self.task(1)["suspended"]), ("done", []))
        result = next(s["text"] for s in self.task(9)["sections"] if s["name"] == "result")
        self.assertIn("Red before the sync and still red, left to their tasks: task/1: fake:w1", result)


class ChainEndTests(unittest.TestCase):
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
        f.config = lambda: {}
        f.uncommitted = lambda task, cwd: True
        f.has_tests = lambda: True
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
        self.assertEqual(args, ("tests", "run", "--task", "--budget", "600"))  # no settings: 10 minutes
        # neither slow nor very-slow at hand-in; --task against the dev branch, named; the filler the same
        self.assertEqual(kwargs["env"], {"ECHO_TESTS_NOT": "slow,very-slow", "ECHO_PR_BASE": "develop"})
        self.assertEqual((fill[:3], fill[-1], fill_kwargs["env"]), (args[:3], "--fill", kwargs["env"]))
        self.assertLessEqual(float(fill[fill.index("--budget") + 1]), 600)
        self.assertEqual(self.prs, [("slow", "very-slow")])  # the PR's check skips what never ran here

    def test_over_the_budget_goes_back_to_make_them_faster(self):
        self.flow.config = lambda: {"budget_end": 120}
        self.answers = [(self.flow.OVER, "over budget: the run spent its 120s of clean time and was killed")]
        self.finish()
        text = self.sent_back()
        self.assertIn("took over 120s of clean time together (wall time less what the machine's load took) and were "
                      "killed", text)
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
            self.assertIn("took over 600s of clean time together (wall time less what the machine's load took) and "
                          "were killed", text)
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
        self.flow.config = lambda: {"budget_end": 10}  # below RERUN_FLOOR from the start
        self.answers = [(1, self.SLOW)]
        self.finish()
        self.assertIn("py:a.T.test_z: too-slow, no time left in the budget to run it again alone", self.sent_back())
        self.assertEqual(len(self.runs), 1)  # nothing run again
        self.assertEqual([c for c in self.calls if c[0] == "field"], [])

    def test_a_run_alone_cut_by_the_budget_is_not_over_budget(self):
        self.answers = [(1, self.SLOW),
                        (self.flow.OVER, "over budget: the run spent its 590s of clean time and was killed")]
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
        self.assertEqual(first[3:5], ("--budget", "600"))
        self.assertEqual(again[2:], ("--id", "py:a.T.test_z", "--budget", "500"))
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
            self.assertEqual(a[a.index("--tier") + 1], "middle")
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
        self.answers = [(0, ""), (2, "usage: tests run ... unrecognized arguments: --fill")]  # an older tests bundle
        self.finish()
        (section,) = [c for c in self.calls if c[:3] == ("section", "9", "filler")]
        self.assertIn("The filler did not run (exit code 2: a tests bundle older than 9", section[3])
        self.assertIn("unrecognized arguments: --fill", section[3])
        self.assertEqual([c for c in self.calls if c[0] in ("add", "field")], [])  # not marked filled: tried again
        self.assertEqual(len(self.prs), 1)


class MergeDevGitTests(unittest.TestCase):
    """merge-dev in a real folder: the dev branch is merged into the chain's branch (conflicts left to the agent),
    and the agent's merge is checked before anything is pushed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.repo = repo = Path(tmp.name).resolve()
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
        f.bundle_version = lambda *a: 20
        f.config = lambda: {"merge": merge or {}}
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
        self.base("_echo/hits/dev.jsonl", "{\"a\": 0}\n")
        self.base("b/bundle.json", "{\n \"name\": \"b\",\n \"version\": \"3\"\n}\n")
        self.write("b/bundle.json", "{\n \"name\": \"b\",\n \"version\": \"4\"\n}\n")
        self.both("_echo/hits/dev.jsonl", "{\"a\": 0}\n{\"chain\": 1}\n", "{\"a\": 0}\n{\"dev\": 1}\n")
        git(self.repo, "switch", "-q", "main")
        self.write("b/bundle.json", "{\n \"name\": \"b\",\n \"version\": \"5\"\n}\n")
        git(self.repo, "commit", "-q", "-am", "dev bumps")
        git(self.repo, "switch", "-q", "chain/x")
        session = self.by_script()
        self.assertEqual(session["agent"], "script")
        self.assertFalse(self.flow.merging(self.repo))  # committed
        self.assertEqual((self.repo / "_echo/hits/dev.jsonl").read_text(encoding="utf-8"),
                         "{\"a\": 0}\n{\"chain\": 1}\n{\"dev\": 1}\n")
        self.assertIn("\"version\": \"6\"", (self.repo / "b/bundle.json").read_text(encoding="utf-8"))
        self.assertEqual(self.task["fields"]["changed_on_purpose"], ["b/bundle.json"])
        self.assertIn("_echo/hits/dev.jsonl: both sides' lines", self.task["fields"]["mechanical"])
        self.assertEqual(self.task["fields"]["merge_head"], self.rev("HEAD"))
        self.assertFalse([c for c in self.calls if c[0] == "spawn"])

    def test_a_clean_merge_needs_no_agent(self):
        self.on_dev("dev.txt", "dev\n")
        self.assertEqual(self.by_script()["agent"], "script")
        self.assertEqual(self.task["fields"]["mechanical"], "no conflicts")

    def test_what_is_left_goes_to_a_spawned_agent_at_the_tier_of_its_files(self):
        self.base("_echo/hits/dev.jsonl", "")
        self.both("_echo/hits/dev.jsonl", "{\"chain\": 1}\n", "{\"dev\": 1}\n")
        self.task["fields"].update({"post_merge": 9, "land": 10})
        self.task["sections"] = [{"name": "description", "text": "d"}, {"name": "tests", "text": "red"}]
        self.write("a.txt", "one\nchain's two\nthree\n")
        git(self.repo, "commit", "-q", "-am", "chain's two")
        self.on_dev("a.txt", "one\ndev's two\nthree\n")
        session = self.by_script({"tiers": [{"glob": "a.*", "tier": "junior"}]})
        self.assertEqual(session["agent"], "script")  # this one is done: the spawned one merges
        (spawn,) = [c for c in self.calls if c[0] == "spawn"]
        self.assertEqual(spawn[:2], ("spawn", "8"))
        self.assertEqual(spawn[spawn.index("--type") + 1], "merge-dev")
        self.assertEqual(spawn[spawn.index("--tier") + 1], "junior")
        self.assertIn("spawned_by=8", spawn)
        self.assertIn("post_merge=9", spawn)
        self.assertIn("--label", spawn)
        (plan,) = [c for c in self.calls if c[:3] == ("section", "20", "merge plan")]
        self.assertIn("_echo/hits/dev.jsonl: both sides' lines", plan[3])
        self.assertIn(f"Left to you:\n- chain/x ({self.repo}): a.txt", plan[3])
        self.assertIn(("section", "20", "tests", "red"), self.calls)
        self.assertNotIn(("section", "20", "description", "d"), self.calls)
        self.assertFalse([c for c in self.calls if c[:3] == ("field", "9", "merge")])  # land follows resolved_by
        self.assertEqual(self.task["fields"]["resolved_by"], 20)
        self.assertTrue(self.flow.merging(self.repo))  # left as it is for the agent

    def test_a_made_file_left_with_other_conflicts_holds_one_side_not_markers(self):
        """Its commands run once the agent settled the sources; meanwhile they must be able to read it (echo's
        install reads _echo/bundles.json first)."""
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
        self.by_script({"default": "junior", "escalate_hunks": 0})
        cfg = {**self.flow.MERGE_DEFAULTS, "default": "junior", "escalate_hunks": 1}
        self.assertEqual(self.flow.merge_tier(self.repo, ["a.txt"], cfg), "junior")
        (self.repo / "a.txt").write_text("<<<<<<< a\nx\n=======\ny\n>>>>>>> b\n" * 2, encoding="utf-8")
        self.assertEqual(self.flow.merge_tier(self.repo, ["a.txt"], cfg), "middle")
        self.assertEqual(self.flow.merge_tier(self.repo, ["a.txt"], self.flow.MERGE_DEFAULTS), "senior")

    def test_a_spawned_merge_and_an_old_tasks_bundle_are_the_agent_s(self):
        self.task["fields"]["spawned_by"] = 7
        self.assertIsNone(self.by_script())
        del self.task["fields"]["spawned_by"]
        self.flow.bundle_version = lambda *a: 19
        self.assertFalse(self.flow.scripted(self.task))

    def test_a_script_merge_that_came_back_goes_to_an_agent(self):
        self.task["fields"]["mechanical"] = "no conflicts"
        self.by_script()
        (spawn,) = [c for c in self.calls if c[0] == "spawn"]
        self.assertEqual(spawn[spawn.index("--tier") + 1], "senior")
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
        slot = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # a folder that exists: its slot is released
        self.addCleanup(slot.cleanup)
        self.slot = slot.name
        self.task = {"id": 8, "type": "merge-dev", "status": "done", "deps": [7], "sections": [],
                     "fields": {"slot": self.slot, "chain": "chain/login", "before": "aaa", "merge_head": "aaa"}}
        self.end = {"id": 7, "type": "chain-end", "fields": {"pr": "https://x/pr/1"}}
        self.others = []
        self.head, self.states, self.green, self.why, self.files = "aaa", ["OPEN"], True, None, []
        self.inside, self.brought, self.commit, self.trigger_code, self.fetch_code = [True], 0, "m1", 0, 0
        self.release_code = 0  # `slots release`: 3 another reservation's or free, 1 a genuine failure
        f.tasks = self.tasks
        f.config = lambda: {}
        f.dev_branch = lambda: "develop"
        f.has_tests = lambda: True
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
        return types.SimpleNamespace(returncode=code, stdout="", stderr="")

    def subprocess_run(self, cmd, **k):
        if cmd[0] == "git":  # fetching dev
            return types.SimpleNamespace(returncode=self.fetch_code, stdout="", stderr="fatal: no network")
        self.triggered.append(cmd[2:])
        return types.SimpleNamespace(returncode=self.trigger_code, stdout="", stderr="on_merged.py: boom")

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

    def later(self):
        """The finish runs again later in a script session: retry set, moved to open, no agent round."""
        self.assertEqual(self.moves(), [("move", "8", "open")])
        self.assertEqual(len(self.field("retry")), 1)
        self.assertNotIn("merge", [c[2] for c in self.calls if c[0] == "section"])
        self.assertFalse(self.merged())


class MergeDevTests(FlowFixture, unittest.TestCase):
    """merge-dev's prepare, finish and what follows the merge, on stand-ins (the old shape: one merge-dev does it all;
    one at a time is the key `dev`, the runner's: test_exclusion, MattFlowKeysTests); the tests run again
    only when the merge changed the chain; dev moving during the finish comes in; a refusal goes back to the agent
    only when the agent can fix it; after the merge the actuality, the event with the merge commit, the branch."""

    # --- finish ---

    def test_a_merge_that_changed_nothing_merges_without_tests(self):
        self.finish()
        self.assertEqual(self.tested, [])
        self.assertTrue(self.merged())
        self.assertIn(("slots", "release", "--force", "--expect-task", "merge-chain/login", "--expect-branch",
                       "chain/login"), self.runs)
        self.assertIn(("field", "8", "slot", "--remove"), self.calls)  # it holds the lock no more
        # the event carries the PR's merge commit, not whatever dev's head is now
        self.assertEqual(self.triggered, [["trigger", "run", "echo:merged-dev", "--", "chain/login", "m1"]])

    def test_a_clean_merge_of_new_dev_commits_runs_the_tests_without_filler(self):
        self.head, self.task["fields"]["merge_head"] = "bbb", "bbb"  # the script's merge, the agent added nothing
        self.finish()
        self.assertEqual(self.tested, [False])  # chain-end filled already
        self.assertEqual(self.field("tested"), ["bbb"])
        self.assertTrue(self.merged())

    def test_after_conflicts_the_tests_run_with_the_filler(self):
        self.head, self.task["fields"]["conflicts"] = "ccc", True
        self.finish()
        self.assertEqual(self.tested, [True])

    def test_a_head_tested_already_is_not_tested_again(self):
        self.head, self.task["fields"]["tested"] = "bbb", "bbb"
        self.finish()
        self.assertEqual(self.tested, [])
        self.assertTrue(self.merged())

    def test_red_tests_merge_nothing(self):
        self.head, self.green = "bbb", False  # hand_in_tests sent it back (or blocked it)
        self.finish()
        self.assertFalse(self.merged())
        self.assertEqual((self.runs, self.triggered), ([], []))

    def test_dev_moving_during_the_tests_comes_in_and_is_tested(self):
        self.head, self.inside = "bbb", [False, True]
        self.finish()
        self.assertEqual(self.brought, 2)  # fetched and merged again after the first test run
        self.assertTrue(self.merged())

    def test_dev_moving_with_conflicts_during_the_finish_goes_back(self):
        self.inside, self.files = [False], ["a.txt"]
        self.flow.bring_dev = lambda task, cwd: self.files if self.brought else (setattr(self, "brought", 1) or [])
        self.finish()
        (section,) = [c for c in self.calls if c[:3] == ("section", "8", "merge")]
        self.assertIn("develop moved on and is merged into the chain again, with conflicts in:\na.txt", section[3])
        self.assertEqual(self.moves(), [("move", "8", "repeat")])
        self.assertFalse(self.merged())

    def test_dev_that_keeps_moving_is_tried_later(self):
        self.inside = [False]
        self.finish()
        self.later()
        self.assertEqual(self.brought, self.flow.MAX_DEV_ROUNDS)
        self.assertIn("moved on 3 times", self.field("retry")[0]["why"])

    def test_a_refusal_with_nothing_new_on_dev_is_tried_later_without_the_agent(self):
        self.why = "gh pr merge: Required status check \"ci\" is expected"
        self.finish()
        self.later()
        self.assertEqual(self.field("merge_attempts"), [1])
        self.assertEqual(self.field("retry")[0]["wait"], 60.0)

    def test_the_wait_grows_with_the_attempts(self):
        self.why, self.task["fields"]["merge_attempts"] = "gh pr merge: status check", 2
        self.finish()
        self.assertEqual(self.field("retry")[0]["wait"], 180.0)

    def test_a_refusal_after_dev_moved_with_conflicts_goes_back(self):
        self.why, self.files = "gh pr merge: not mergeable", ["a.txt"]
        self.flow.bring_dev = lambda task, cwd: self.files if self.brought else (setattr(self, "brought", 1) or [])
        self.finish()
        (section,) = [c for c in self.calls if c[:3] == ("section", "8", "merge")]
        self.assertIn("not mergeable", section[3])
        self.assertIn("with conflicts in:\na.txt", section[3])
        self.assertEqual(self.moves(), [("move", "8", "repeat")])

    def test_a_closed_pr_is_blocked_at_once(self):
        self.why, self.states = "gh pr merge: Pull request is closed", ["OPEN", "CLOSED"]
        self.finish()
        (move,) = self.moves()
        self.assertEqual(move[:3], ("move", "8", "blocked"))
        self.assertIn("is closed", move[4])

    def test_a_permission_refusal_is_blocked_at_once(self):
        self.why = "gh pr merge: GraphQL: viewer does not have permission to merge (403)"
        self.finish()
        (move,) = self.moves()
        self.assertEqual(move[:3], ("move", "8", "blocked"))
        self.assertIn("a person fixes", move[4])
        self.assertEqual(self.brought, 1)  # only the look at dev before the tests

    def test_a_base_branch_policy_is_blocked_at_once(self):
        self.why = "gh pr merge: the base branch policy prohibits the merge"
        self.finish()
        self.assertEqual(self.moves()[0][:3], ("move", "8", "blocked"))

    @tags("cpu-low")  # the flow's own code on stand-ins: no git, no gh
    def test_a_repository_that_does_not_allow_merge_commits_is_blocked_at_once(self):
        self.why = "gh pr merge: GraphQL: Merge commits are not allowed on this repository."
        self.finish()
        self.assertEqual([m[:3] for m in self.moves()], [("move", "8", "blocked")])  # a person changes the setting
        said = next(c[3] for c in self.calls if c[:3] == ("section", "8", "merge"))
        self.assertIn("Merge commits are not allowed", said)

    @tags("cpu-low")
    def test_a_repository_that_requires_a_linear_history_is_blocked_at_once(self):
        self.why = "gh pr merge: GraphQL: This repository requires a linear history."
        self.finish()
        self.assertEqual([m[:3] for m in self.moves()], [("move", "8", "blocked")])

    @tags("cpu-low")
    def test_a_merge_queue_blocks_at_once_and_names_the_way_out(self):
        # gh 2.91.0 refuses --delete-branch where the base branch requires a merge queue, before it merges
        self.why = ("gh pr merge: X Cannot use `-d` or `--delete-branch` when merge queue enabled")
        self.finish()
        (move,) = self.moves()
        self.assertEqual(move[:3], ("move", "8", "blocked"))
        self.assertIn("merge queue", move[4])
        self.assertIn("a person merges the PR", move[4])
        said = next(c[3] for c in self.calls if c[:3] == ("section", "8", "merge"))
        self.assertIn("--delete-branch", said)

    def test_a_head_pushed_meanwhile_is_tried_later(self):
        self.why = "gh pr merge: GraphQL: Head branch was modified. Review and try the merge again."
        self.finish()
        self.later()

    def test_git_or_gh_failing_is_tried_later(self):
        self.why = self.flow.FlowError("git push: could not resolve host")
        self.finish()
        self.later()
        self.assertIn("could not resolve host", self.field("retry")[0]["why"])

    def test_the_fifth_attempt_is_blocked(self):
        self.why, self.task["fields"]["merge_attempts"] = "gh pr merge: status check", 4
        self.finish()
        (move,) = self.moves()
        self.assertEqual(move[:3], ("move", "8", "blocked"))
        self.assertIn("could not be merged 5 times", move[4])

    def test_a_pr_merged_already_only_does_what_follows(self):
        self.states = ["MERGED"]
        self.flow.merge_ready = lambda task, cwd: self.fail("nothing to check: it is merged")
        self.finish()
        self.assertEqual(len(self.triggered), 1)

    @tags("cpu-low")
    def test_a_branch_that_cannot_be_deleted_after_the_merge_is_retried(self):
        # the PR landed, the cleanup failed: not a refused merge (no bring_dev, no block), the finish runs again
        self.flow.git_code = self.failing_code("update-ref", "-d")
        self.finish()
        self.assertTrue(self.merged())
        self.assertEqual(self.moves(), [("move", "8", "open")])
        self.assertEqual((self.field("cleanup_attempts"), self.field("merge_attempts")), ([1], []))
        note = next(c[3] for c in self.calls if c[:3] == ("section", "8", "cleanup"))
        self.assertIn("its cleanup is not done", note)
        self.assertFalse([c for c in self.calls if c[:3] == ("section", "8", "merge")])
        self.assertEqual(self.brought, 1)  # the look at dev before the tests only, not a merge_refused's

    @tags("cpu-low")
    def test_a_slot_that_still_holds_the_branch_keeps_the_task_and_its_slot(self):
        # slots release failed: the branch is still checked out there, so the merge is not finished and the slot stays
        self.flow.worktree_of = lambda branch: Path(self.slot)
        self.finish()
        self.assertTrue(self.merged())
        self.assertEqual(self.moves(), [("move", "8", "open")])
        self.assertEqual(self.field("cleanup_attempts"), [1])
        self.assertIn(("slots", "release", "--force", "--expect-task", "merge-chain/login", "--expect-branch",
                       "chain/login"), self.runs)
        self.assertNotIn(("field", "8", "slot", "--remove"), self.calls)  # a retry runs the release again
        self.assertEqual(self.triggered, [])  # after_merge is not reached

    @tags("cpu-low")
    def test_a_merged_task_frees_its_slot_on_the_retry(self):
        # the merge landed in a cut run: only the release and what follows are left, and the release is resumed
        self.task["fields"]["merged"] = True
        self.flow.worktree_of = lambda branch: Path(self.slot)
        self.finish()
        self.assertEqual(self.moves(), [("move", "8", "open")])
        self.assertEqual(self.triggered, [])
        self.flow.worktree_of = lambda branch: None  # the hold is gone: the retry frees the slot and finishes
        self.finish()
        self.assertIn(("field", "8", "slot", "--remove"), self.calls)
        self.assertEqual(len(self.triggered), 1)

    def test_a_closed_pr_found_at_finish_is_blocked(self):
        self.states = ["CLOSED"]
        self.finish()
        self.assertEqual(self.moves()[0][:3], ("move", "8", "blocked"))

    def test_no_pr_is_blocked(self):
        self.end["fields"] = {}
        self.finish()
        (move,) = self.moves()
        self.assertEqual(move[:3], ("move", "8", "blocked"))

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

    @tags("cpu-low")
    def test_the_event_is_written_down_before_the_branch_goes(self):
        self.flow.after_merge(self.task, "https://x/pr/1")
        sections = [c[3] for c in self.calls if c[:3] == ("section", "8", "merged-dev")]
        self.assertEqual(sections, ["echo:merged-dev chain/login m1: firing", "echo:merged-dev chain/login m1: fired"])
        self.assertIn(("update-ref", "-d", "refs/heads/chain/login", "aaa"), self.gits)

    def test_without_the_merge_commit_from_gh_dev_s_head_says_so(self):
        self.commit, self.head = "", "d1"
        self.flow.after_merge(self.task, "https://x/pr/1")
        self.assertEqual(self.triggered[0][-1], "d1")
        section = [c for c in self.calls if c[:3] == ("section", "8", "merged-dev")][-1]
        self.assertIn("gh did not name the merge commit", section[3])

    @tags("cpu-low")
    def test_no_merge_commit_and_no_fetch_fires_nothing_and_keeps_the_branch(self):
        self.commit, self.fetch_code = "", 1
        self.flow.has_origin = lambda cwd: True
        self.flow.after_merge(self.task, "https://x/pr/1")
        self.assertEqual(self.triggered, [])
        (section,) = [c for c in self.calls if c[:3] == ("section", "8", "merged-dev")]
        self.assertIn("not fired", section[3])
        self.assertIn("run mattflow finish-merge 8", section[3])
        self.assertEqual(self.field("fired"), [])
        self.assertFalse([a for a in self.gits if a[:1] == ("push",)])  # not deleted: the merge commit is unknown

    def test_a_failing_subscriber_is_written_down_and_the_merge_stands(self):
        self.trigger_code = 1
        self.flow.after_merge(self.task, "https://x/pr/1")
        section = [c for c in self.calls if c[:3] == ("section", "8", "merged-dev")][-1]
        self.assertIn("trigger run echo:merged-dev -- chain/login m1", section[3])
        self.assertIn("boom", section[3])
        self.assertEqual(self.field("fired"), ["m1"])
        self.assertEqual(self.moves(), [])

    def test_each_step_once(self):
        self.task["fields"].update(actuality=True, fired="m1")
        self.flow.after_merge(self.task, "https://x/pr/1")
        self.assertEqual((self.runs, self.triggered), ([], []))

    # --- the branch deletion: each ref once, only at the merged head ---

    @tags("cpu-low")
    def test_both_branches_are_deleted_and_the_notes_go(self):
        self.cleanup_stand_in()
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual((len(self.called("push")), len(self.called("update-ref"))), (1, 1))
        self.assertEqual((self.field("cleanup_remote"), self.field("cleanup_local")), ([True], [True]))
        self.assertIn(("section", "8", "cleanup", "--remove"), self.calls)

    @tags("cpu-low")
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

    @tags("cpu-low")
    def test_a_remote_failure_is_retried_without_another_local_delete(self):
        self.cleanup_stand_in()
        self.push_code = 1
        self.assertFalse(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual((self.field("cleanup_remote"), self.field("cleanup_local")), ([], [True]))
        self.push_code = 0
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual(len(self.called("push")), 2)
        self.assertEqual(len(self.called("update-ref")), 1)  # done once: a retry does not delete it again

    @tags("cpu-low")
    def test_missing_branches_are_done(self):
        self.cleanup_stand_in()
        self.refs = {}
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual((self.called("push"), self.called("update-ref")), ([], []))
        self.assertEqual((self.field("cleanup_remote"), self.field("cleanup_local")), ([True], [True]))

    @tags("cpu-low")
    def test_a_remote_branch_that_moved_on_is_left(self):
        self.cleanup_stand_in()
        self.refs = {"remote": "h2"}  # not where the merge landed: someone's new work, never deleted
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual(self.called("push"), [])
        self.assertIn("origin/chain/login is at h2", self.cleanup()[-1])
        self.assertEqual(self.field("cleanup_remote"), [True])

    @tags("cpu-low")
    def test_a_local_branch_that_moved_on_is_left(self):
        self.cleanup_stand_in()
        self.refs = {"local": "h2"}
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual(self.called("update-ref"), [])
        self.assertIn("the local branch chain/login is at h2", self.cleanup()[-1])
        self.assertEqual(self.field("cleanup_local"), [True])

    @tags("cpu-low")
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

    @tags("cpu-low")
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

    @tags("cpu-low")
    def test_a_ref_at_the_attempted_head_only_is_left(self):
        self.cleanup_stand_in()
        del self.task["fields"]["merged_head"]
        self.task["fields"]["attempted_head"] = "aaa"
        self.head = "bbb"
        self.refs = {"local": "aaa"}  # never landed: bbb was merged
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual(self.called("update-ref"), [])
        self.assertIn("the local branch chain/login is at aaa", self.cleanup()[-1])

    @tags("cpu-low")
    def test_without_a_verifiable_merged_head_the_refs_are_left(self):
        self.cleanup_stand_in()
        del self.task["fields"]["merged_head"]
        self.commit = ""  # gh cannot name the merge commit: what landed is unknowable
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertEqual((self.called("push"), self.called("update-ref")), ([], []))
        self.assertIn("the chain's branch is left", self.cleanup()[-1])

    @tags("cpu-low")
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

    @tags("cpu-low")
    def test_a_left_local_keeps_its_note_after_the_remote_retry(self):
        self.cleanup_stand_in()
        self.refs = {"remote": "h1", "local": "h2"}  # ours remote, moved local
        self.push_code = 1
        self.assertFalse(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.push_code = 0
        self.assertTrue(self.flow.after_merge(self.task, "https://x/pr/1"))
        self.assertIn("the local branch chain/login is at h2", self.cleanup()[-1])
        self.assertEqual(len(self.field("cleanup_local_left")), 1)

    @tags("cpu-low")
    def test_a_reassigned_slot_after_a_cut_run_is_not_released(self):
        self.task["fields"]["merged"] = True  # the merge landed; only the slot field is stale
        self.release_code = 3  # another task's, or already free: `slots release` left it
        self.finish()
        self.assertIn(("field", "8", "slot", "--remove"), self.calls)  # our stale field goes
        self.assertEqual(self.moves(), [])  # not retried: the slot is not ours any more
        self.assertEqual(len(self.triggered), 1)  # the merge is finished

    @tags("cpu-low")
    def test_a_release_failing_for_another_reason_is_retried(self):
        self.task["fields"]["merged"] = True
        self.release_code = 1  # a dirty worktree we could not clean, a lock: ours to try again
        self.finish()
        self.assertEqual(self.moves(), [("move", "8", "open")])
        self.assertEqual(self.field("cleanup_attempts"), [1])
        self.assertNotIn(("field", "8", "slot", "--remove"), self.calls)
        self.assertEqual(self.triggered, [])  # after_merge waits

    # --- prepare, the script session, finish-merge ---

    def prepare(self, **data):
        self.task["status"] = "work"
        del self.task["fields"]["slot"]
        return self.flow.prepare_merge({"task": self.task, **data})

    def test_prepare_waits_for_no_other_merge_dev_the_key_dev_does(self):
        self.others = [{"id": 9, "type": "merge-dev", "status": "done", "fields": {"slot": "s9"}}]
        out = self.prepare()
        self.assertIn("is merged for you when you hand in", out["input"])
        self.assertEqual(self.brought, 1)
        self.assertNotIn("list", [c[0] for c in self.calls])  # no other task is looked at

    def test_the_new_shape_tells_the_agent_who_tests_and_who_lands(self):
        self.task["fields"].update(post_merge=9, land=10)
        out = self.prepare()
        self.assertIn("task #9 runs the chain's tests and task #10 merges its PR https://x/pr/1", out["input"])
        self.assertNotIn("is merged for you", out["input"])

    def test_a_retry_is_a_script_session(self):
        self.task["fields"]["retry"] = {"why": "status check", "wait": 120}
        out = self.prepare()
        self.assertEqual((out["agent"], Path(out["model"]).name, out["input"]), ("script", "mattflow_tests.py",
                                                                                   "merge-dev"))
        self.assertEqual(self.brought, 0)

    def test_a_pr_merged_already_needs_no_agent(self):
        self.states = ["MERGED"]
        self.assertEqual(self.prepare()["agent"], "script")

    @tags("cpu-low")
    def test_a_merged_task_keeps_the_stored_wait_for_its_cleanup_retry(self):
        # the cleanup set a wait; a prepare that resets it to 0 would burn every attempt at once
        self.task["fields"].update(merged=True, retry={"why": "the chain's branch could not be deleted", "wait": 60})
        out = self.prepare()
        self.assertEqual((out["agent"], out["input"]), ("script", "merge-dev"))
        self.assertEqual(self.field("retry")[-1], {"why": "the chain's branch could not be deleted", "wait": 60})

    @tags("cpu-low")
    def test_an_already_merged_pr_keeps_the_stored_wait(self):
        self.states = ["MERGED"]
        self.task["fields"]["retry"] = {"why": "the chain's branch could not be deleted", "wait": 120}
        self.prepare()
        self.assertEqual(self.field("retry")[-1], {"why": "the chain's branch could not be deleted", "wait": 120})

    @tags("cpu-low")
    def test_the_finish_prepare_retry_cycle_keeps_the_cleanup_wait(self):
        # the finish fails its cleanup and sets a wait; prepare keeps it (0 would burn every attempt at once) and the
        # retry sleeps it
        self.flow.git_code = self.failing_code("update-ref", "-d")
        self.finish()
        (retry,) = self.field("retry")
        self.assertEqual(retry["wait"], 60.0)
        self.task["status"] = "work"
        self.task["fields"].pop("slot", None)
        out = self.flow.prepare_merge({"task": self.task})
        self.assertEqual((out["agent"], out["input"]), ("script", "merge-dev"))
        self.assertEqual(self.field("retry")[-1], retry)  # not reset to 0
        self.flow.retry_merge(8)
        self.assertIn(("sleep", 60.0), self.calls)

    def test_the_script_session_waits_then_hands_in(self):
        self.task["fields"]["retry"] = {"why": "x", "wait": 120}
        self.flow.retry_merge(8)
        self.assertEqual(self.calls[1:], [("sleep", 120.0), ("field", "8", "retry", "--remove"),
                                          ("move", "8", "done")])

    def test_finish_merge_runs_a_done_or_blocked_finish_again(self):
        self.flow.finish_again("8")
        self.assertEqual(self.field("retry"), [{"why": "by hand", "wait": 0}])
        self.assertEqual(self.moves(), [("move", "8", "open")])
        self.task["status"] = "work"
        with self.assertRaises(self.flow.FlowError):
            self.flow.finish_again("8")

    def test_finish_merge_refuses_the_new_shape_and_names_the_move(self):
        self.task["fields"].update(post_merge=9, land=10)
        with self.assertRaises(self.flow.FlowError) as e:
            self.flow.finish_again("8")
        self.assertIn("run tasks move ID open", str(e.exception))
        self.assertEqual(self.moves(), [])

    def test_the_new_shape_s_finish_is_only_the_merge_check(self):
        self.task["fields"].update(post_merge=9, land=10)
        checked = []
        self.flow.merge_ready = lambda task, cwd: checked.append(cwd) or True
        self.head = "bbb"  # moved: the old shape would test it here
        self.finish()
        self.assertEqual(checked, [Path(self.slot)])
        self.assertEqual((self.tested, self.brought, self.moves(), self.runs), ([], 0, [], []))
        self.assertFalse(self.merged())
        self.assertNotIn(("field", "8", "slot", "--remove"), self.calls)  # the slot stays for tests and land

    def test_the_new_shape_without_the_merge_s_folder_is_blocked_never_handed_on(self):
        self.task["fields"].update(post_merge=9, land=10)
        del self.task["fields"]["slot"]
        checked = []
        self.flow.merge_ready = lambda task, cwd: checked.append(cwd) or True
        self.finish()
        (move,) = self.moves()
        self.assertEqual(move[:3], ("move", "8", "blocked"))  # its tests would run on a fresh folder, not the merge
        self.assertIn("field slot", move[4])
        self.assertEqual(checked, [])

    def test_without_the_field_land_it_is_the_old_shape(self):
        # a plan cut short between merge-dev's fields post_merge and land: merge-dev tests and lands it itself
        self.task["fields"]["post_merge"] = 9
        self.assertIn("is merged for you when you hand in", self.prepare()["input"])
        self.task["status"], self.task["fields"]["slot"] = "done", self.slot
        self.head, self.task["fields"]["merge_head"] = "bbb", "bbb"
        self.finish()
        self.assertEqual(self.tested, [False])
        self.assertTrue(self.merged())
        self.flow.finish_again("8")  # not refused as the new shape
        self.assertEqual(self.moves()[-1], ("move", "8", "open"))

    def test_prepare_refuses_a_runner_that_keeps_no_keys_before_taking_a_slot(self):
        self.flow.bundle_version = lambda cwd, name: 19 if name == "runner" else None
        taken = []
        self.flow.slot_for = lambda *a: taken.append(a) or Path(self.slot)
        with self.assertRaises(self.flow.FlowError) as e:
            self.prepare()
        self.assertIn("needs the runner bundle 20 or newer", str(e.exception))
        self.assertEqual((taken, self.brought), ([], 0))


class AfterMergeTests(FlowFixture, unittest.TestCase):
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

    def test_merge_dev_without_the_field_land_leaves_both_nothing_to_do(self):
        # a plan cut short before merge-dev's field land: merge-dev of the old shape tested and landed it itself
        del self.task["fields"]["land"]
        self.head, self.task["fields"]["conflicts"] = "bbb", True
        landed = []
        self.flow.merge_pr = lambda *a: landed.append(a)
        self.flow.run_post(9)
        self.run_land()
        self.assertEqual((self.handed, self.brought, landed, self.runs, self.triggered), ([], 0, [], [], []))
        self.assertEqual(self.moves(), [("move", "9", "done"), ("move", "10", "done")])

    def test_both_are_script_sessions_land_in_the_root(self):
        post = self.flow.prepare_after({"task": self.post})
        self.assertEqual((post["agent"], Path(post["model"]).name, post["cwd"], post["input"]),
                         ("script", "mattflow_tests.py", self.slot, "post-merge-tests"))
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
        self.assertIn(("slots", "release", "--force", "--expect-task", "merge-chain/login", "--expect-branch",
                       "chain/login"), self.runs)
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

    @tags("cpu-low")
    def test_a_land_cut_short_does_only_what_is_left(self):
        self.task["fields"]["merged"] = True
        self.land["fields"].update(actuality=True)
        self.flow.merge_pr = lambda *a: self.fail("merged already")
        self.run_land()
        self.assertFalse([r for r in self.runs if r[:1] == ("tests",)])  # the actuality merge ran before
        self.assertEqual(self.field(10, "fired"), ["m1"])
        self.assertEqual(self.moves(), [("move", "10", "done")])

    @tags("cpu-low")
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

    @tags("cpu-low")
    def test_the_retry_deletes_the_branch_and_settles_the_note(self):
        self.flow.git_code = self.failing_code("update-ref", "-d")
        self.run_land()
        self.flow.git_code = self.git_code  # the retry: merged already, the deletion works now
        self.flow.run_land(10)
        self.assertIn(("section", "10", "cleanup", "--remove"), self.calls)
        self.assertIn(("move", "10", "done"), self.moves())
        self.assertEqual(self.runs.count(("tests", "merged", "chain/login", "--into", "develop")), 1)  # not again
        self.assertEqual(len([a for a in self.gits if a[:1] == ("update-ref",)]), 2)  # failed once, then deleted

    @tags("cpu-low")
    def test_the_fifth_cleanup_failure_blocks_land(self):
        self.flow.git_code = self.failing_code("update-ref", "-d")
        self.land["fields"]["cleanup_attempts"] = 4
        self.run_land()
        (move,) = self.moves()
        self.assertEqual(move[:3], ("move", "10", "blocked"))
        self.assertIn("the chain's branch could not be deleted 5 times", move[4])
        self.assertEqual(self.field(8, "merged"), [True])  # the merge stands

    @tags("cpu-low")
    def test_a_slot_that_still_holds_the_branch_keeps_land_open(self):
        self.flow.worktree_of = lambda branch: Path(self.slot)
        self.run_land()
        self.assertEqual(self.field(8, "merged"), [True])
        self.assertEqual(self.moves(), [("move", "10", "open")])
        self.assertEqual(self.field(10, "cleanup_attempts"), [1])
        self.assertIn(("slots", "release", "--force", "--expect-task", "merge-chain/login", "--expect-branch",
                       "chain/login"), self.runs)
        self.assertNotIn(("field", "8", "slot", "--remove"), self.calls)  # kept for the retry
        self.assertEqual(self.field(10, "fired"), [])  # after_merge is not reached

    @tags("cpu-low")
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

    @tags("cpu-low")
    def test_a_reassigned_slot_is_not_released_and_land_finishes(self):
        self.task["fields"]["merged"] = True  # the merge landed; only the slot field is stale
        self.release_code = 3
        self.post["status"] = "done"
        self.flow.run_land(10)
        self.assertIn(("field", "8", "slot", "--remove"), self.calls)
        self.assertIn(("move", "10", "done"), self.moves())  # the slot is another task's: not ours to wait for

    @tags("cpu-low")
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
    """mattrefresh.py from the bundle's sources, over a fresh mattflow (the module it imports as `flow`)."""
    flow = load_flow()
    saved = sys.modules.get("mattflow")
    sys.modules["mattflow"] = flow
    try:
        spec = importlib.util.spec_from_file_location(
            "mattrefresh_unit", SOURCE / "bundles/matt-flow/files/scripts/mattrefresh.py")
        refresh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(refresh)
    finally:
        if saved is None:
            del sys.modules["mattflow"]
        else:
            sys.modules["mattflow"] = saved
    return refresh


@tags("cpu-low")  # git and gh stand-ins: the arguments merge_pr hands them
class MergePrCommandTests(unittest.TestCase):
    """`merge_pr` alone: what it hands to git and gh - the chain's branch pushed, gh merging it with a merge commit,
    the commit tested here matched and the branch deleted, merge-dev's result as the merge commit's body. A nonzero
    once the PR is MERGED is cleanup, not a refused merge: written down on the task unless it is the slot's own local
    branch, which the merge's steps delete afterwards."""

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

    def test_the_chain_is_merged_with_a_merge_commit_and_its_branch_deleted(self):
        self.assertIsNone(self.flow.merge_pr(self.task, Path("slot"), "https://x/pr/1"))
        push, merge = self.runs
        self.assertEqual(push, ["git", "push", "-q", "origin", "HEAD:refs/heads/chain/login"])
        self.assertEqual(merge[:4], ["gh", "pr", "merge", "https://x/pr/1"])
        self.assertIn("--merge", merge)
        self.assertNotIn("--squash", merge)
        self.assertEqual(merge[merge.index("--match-head-commit") + 1], "h1")  # only the commit tested lands
        self.assertIn("--delete-branch", merge)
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

    def test_gh_only_failing_on_the_branch_the_slot_holds_is_merged(self):
        self.gh_fails("MERGED", "failed to delete local branch chain/login: failed to run git: error: cannot delete "
                                "branch 'chain/login' used by worktree at '/slots/9'")
        self.assertIsNone(self.flow.merge_pr(self.task, Path("slot"), "https://x/pr/1"))
        self.assertEqual(self.cleanup(), [])  # the merge's steps delete that branch once the slot is freed

    def test_a_local_delete_that_is_not_the_slot_s_is_written_down(self):
        # the same prefix, another cause: a permission-denied ref lock would have been swallowed as the slot's
        self.gh_fails("MERGED", "failed to delete local branch chain/login: failed to run git: error: cannot lock ref "
                                "'refs/heads/chain/login': Unable to create 'chain/login.lock': Permission denied")
        self.assertIsNone(self.flow.merge_pr(self.task, Path("slot"), "https://x/pr/1"))  # it did land
        (note,) = self.cleanup()
        self.assertIn("Permission denied", note)

    def test_a_merge_that_fails_for_another_reason_after_the_merge_is_reported(self):
        self.gh_fails("MERGED", "failed to delete remote branch: the network")  # merged, but not only the slot's
        self.assertIsNone(self.flow.merge_pr(self.task, Path("slot"), "https://x/pr/1"))
        (note,) = self.cleanup()
        self.assertIn("the network", note)


@tags("cpu-low")  # gh and the slot released first are stand-ins
class AcceptTests(unittest.TestCase):
    """`accept`: an owner check's PR merged into the chain with a merge commit. A nonzero once the PR is MERGED is
    cleanup, not a refusal: written down and the chain goes on. The slot is freed first, so even a local delete
    failure here is not the merge-dev slot's: it is written down too."""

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
        self.work = {"id": 7, "fields": {"pr": "https://x/pr/1"}}

    def echo(self, *a, **k):
        self.calls.append(a)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    def tasks(self, *a):
        self.calls.append(a)
        return None

    def spawn(self, cmd, **k):
        return types.SimpleNamespace(returncode=self.code, stdout="", stderr=self.said)

    def field(self, name):
        return [c[3] for c in self.calls if c[:3] == ("field", "7", name)]

    def cleanup(self):
        return [c[3] for c in self.calls if c[:3] == ("section", "7", "cleanup")]

    def test_a_clean_merge_takes_the_work(self):
        self.state = "MERGED"
        self.flow.accept(self.work)
        self.assertEqual((self.field("merged"), self.cleanup()), (["true"], []))

    def test_a_refused_merge_is_an_error(self):
        self.code, self.said = 1, "GraphQL: boom"
        with self.assertRaises(self.flow.FlowError) as caught:
            self.flow.accept(self.work)
        self.assertIn("GraphQL: boom", str(caught.exception))
        self.assertEqual(self.field("merged"), [])

    def test_a_nonzero_after_the_merge_is_written_down_and_the_work_takes_it(self):
        self.state, self.code = "MERGED", 1
        self.said = ("failed to delete local branch task/7: failed to run git: error: cannot delete branch 'task/7' "
                     "used by worktree at '/slots/9'")
        self.flow.accept(self.work)
        self.assertEqual(self.field("merged"), ["true"])
        (note,) = self.cleanup()
        self.assertIn("failed to delete local branch task/7", note)


class TestsRefreshTests(unittest.TestCase):
    """The tests-refresh task: what an echo:merged-dev drafts (a refresh, "make the tests faster"), and the refresh's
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
        f.config = lambda: {}
        f.has_tests = lambda: True
        f.echo = self.echo
        f.git = self.git
        f.has_origin = lambda cwd: True
        f.dev_branch = lambda: "develop"
        f.worktree_of = lambda branch: None
        self.refresh.tests_version = lambda: 12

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
        self.refresh.merged_dev(chain, commit)

    # --- what a merge into dev drafts ---

    def test_stale_tests_make_a_draft_refresh_task_without_a_tier(self):
        self.rows = [self.row("a", 0.5), self.row("b", 0.6), self.row("c", 0.0, "slow")]
        self.merged()
        (add,) = self.adds()
        self.assertEqual(add[1], "tests refresh: 2 test(s) at or below 0.5 on develop")
        self.assertEqual(add[add.index("--type") + 1], "tests-refresh")
        self.assertNotIn("--tier", add)  # it brings its own model: none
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
        self.flow.config = lambda: {"draft_pause_hours": 0}
        self.listed = [self.other("tests refresh", "dropped", "tests-refresh")]
        self.merged()
        self.assertEqual(len(self.adds()), 1)

    def test_no_stale_tests_no_draft(self):
        self.rows = [self.row("a", 0.6), self.row("b", 1.0)]
        self.merged()
        self.assertEqual(self.adds(), [])

    def test_without_the_tests_bundle_nothing_is_asked(self):
        self.flow.has_tests = lambda: False
        self.merged()
        self.assertEqual((self.runs, self.calls), ([], []))

    def test_a_tests_bundle_older_than_12_is_an_error_not_a_draft(self):
        self.rows = [self.row("a", 0.1)]
        for version in (11, 0):  # 0: not installed / no record
            self.refresh.tests_version = lambda: version
            with self.assertRaises(self.flow.FlowError) as e:
                self.merged()
            self.assertIn("needs 12", str(e.exception))
            self.assertIn("bundle upgrade", str(e.exception))
        self.assertEqual((self.runs, self.adds()), ([], []))  # nothing asked, nothing drafted

    def test_a_failing_test_list_says_why(self):
        self.echo = lambda *a, **k: types.SimpleNamespace(returncode=2, stdout="", stderr="usage: tests list: boom")
        self.flow.echo = self.echo
        with self.assertRaises(self.flow.FlowError) as e:
            self.merged()
        self.assertIn("`run tests list --json` failed: usage: tests list: boom", str(e.exception))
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
        self.assertEqual(add[add.index("--tier") + 1], "middle")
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
        self.flow.config = lambda: {"budget_release": 100}
        self.rows = [self.row("a", 1.0, "fast", 71.0)]
        self.merged()
        self.assertEqual([a[1] for a in self.adds()], ["make the tests faster"])

    def test_the_release_runs_in_parallel_so_the_sum_is_divided(self):
        self.rows = [self.row("a", 1.0, "fast", 1500.0)]
        self.flow.config = lambda: {"release_parallel": 2}  # 750s of 1800s
        self.merged()
        self.assertEqual(self.adds(), [])
        self.flow.config = lambda: {"release_parallel": 1}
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
        self.flow.config = lambda: {"draft_pause_hours": 1e6}
        self.merged()
        self.assertEqual(self.adds(), [])

    def test_both_drafts_in_one_merge(self):
        self.rows = [self.row("a", 0.0, "fast", 1500.0)]
        self.merged()
        self.assertEqual([a[1] for a in self.adds()],
                         ["tests refresh: 1 test(s) at or below 0.5 on develop", "make the tests faster"])

    def test_the_event_script_is_bound_by_the_bundle(self):
        meta = json.loads((SOURCE / "bundles/matt-flow/bundle.json").read_text(encoding="utf-8"))
        self.assertIn(["echo:merged-dev", "scripts/mattrefresh.py", "merged-dev"], meta["triggers"])
        kinds = json.loads((SOURCE / "bundles/matt-flow/files/scripts/tasks.d/matt-flow.json")
                           .read_text(encoding="utf-8"))
        self.assertIn("tests-refresh", kinds["own_model"])  # no tier needed: it runs without a model
        self.assertEqual(kinds["types"]["tests-refresh"], "scripts/mattrefresh.py")

    # --- the refresh's run ---

    def test_prepare_gives_a_slot_on_its_own_branch_at_dev(self):
        got = []
        self.flow.slot_for = lambda name, branch, base: got.append((name, branch, base)) or Path("slot12")
        out = self.refresh.prepare_refresh({"task": {"id": 12}})
        self.assertEqual(got, [("refresh12", "refresh/12", "develop")])
        self.assertEqual((out["agent"], out["cwd"], out["input"]), ("script", str(Path("slot12")), "tests-refresh"))
        self.assertTrue(out["model"].endswith("mattrefresh.py"))  # the session is the script itself
        self.assertIn(("field", "12", "slot", json.dumps(str(Path("slot12")))), self.calls)

    def test_prepare_waits_when_all_slots_are_taken(self):
        self.flow.slot_for = lambda *a: "all slots are taken"
        self.assertEqual(self.refresh.prepare_refresh({"task": {"id": 12}}), {"wait": "all slots are taken"})

    def test_prepare_refuses_an_old_tests_bundle_before_taking_a_slot(self):
        self.refresh.tests_version = lambda: 9
        self.flow.slot_for = lambda *a: self.fail("a slot was taken")
        with self.assertRaises(self.flow.FlowError):
            self.refresh.prepare_refresh({"task": {"id": 12}})

    def test_the_run_is_only_the_filler_on_dev_s_head_within_the_budget(self):
        self.answers = [(0, self.FILLER)]
        self.refresh.run_refresh(12)
        args, kwargs = self.filler_run()
        self.assertEqual(args, ("tests", "run", "--task", "--budget", "600", "--fill"))  # nothing its own: filler only
        self.assertEqual(kwargs["env"], {"ECHO_TESTS_NOT": "very-slow", "ECHO_PR_BASE": "origin/develop"})
        self.assertEqual(Path(kwargs["cwd"]), Path("slot12"))
        self.assertIn(("fetch", "-q", "origin", "develop"), self.gits)
        self.assertIn(("merge", "-q", "--ff-only", "origin/develop"), self.gits)  # a slot kept from an earlier try

    def test_the_budget_is_a_setting(self):
        self.flow.config = lambda: {"budget_refresh": 90}
        self.answers = [(0, self.FILLER)]
        self.refresh.run_refresh(12)
        self.assertEqual(self.filler_run()[0][3:5], ("--budget", "90"))

    def test_each_failure_becomes_a_draft_fix_task_with_no_chain(self):
        self.answers = [(0, self.FILLER)]
        self.listed = [{"id": 50, "title": "fix test py:a.T.test_y: it is flaky", "status": "draft"}]
        self.refresh.run_refresh(12)
        (add,) = self.adds()
        self.assertEqual(add[1], "fix test py:a.T.test_x: it fails")
        self.assertEqual(add[add.index("--tier") + 1], "middle")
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
        self.answers = [(0, self.FILLER), (2, "unrecognized arguments: --no-decay")]  # an older tests bundle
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
        self.assertIn("The filler did not run (exit code 2: a tests bundle older than 9", section[3])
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
        with mock.patch.dict(sys.modules, {"mattflow_tests": types.SimpleNamespace(beat=lambda stop: None)}), \
                mock.patch.dict(os.environ, {"ECHO_TASK_SCOPE": "12"}), \
                mock.patch.object(sys, "stdin", io.StringIO("")):
            self.assertEqual(self.refresh.run_as_agent(), 0)
        (move,) = self.moves()
        self.assertEqual(move[:3], ("move", "12", "blocked"))
        self.assertIn("fast-forward", move[4])
        self.assertEqual([r for r in self.runs if r[0][:2] in (("tests", "run"), ("slots", "release"))], [])
        self.assertNotIn(("branch", "-D", "refresh/12"), self.gits)

    def test_the_session_is_the_script_itself(self):
        got = []
        self.refresh.run_refresh = got.append
        with mock.patch.dict(sys.modules, {"mattflow_tests": types.SimpleNamespace(beat=lambda stop: None)}), \
                mock.patch.dict(os.environ, {"ECHO_TASK_SCOPE": "12"}), \
                mock.patch.object(sys, "stdin", io.StringIO("the prompt")):
            self.assertEqual(self.refresh.run_as_agent(), 0)
        self.assertEqual(got, [12])

    def test_the_event_is_a_command_of_the_script(self):
        got = []
        self.refresh.merged_dev = lambda *a: got.append(a)
        streams = (io.TextIOWrapper(io.BytesIO()), io.TextIOWrapper(io.BytesIO()))  # main() reconfigures them
        with mock.patch.object(sys, "stdout", streams[0]), mock.patch.object(sys, "stderr", streams[1]):
            self.assertEqual(self.refresh.main(["merged-dev", "chain/login", "m1"]), 0)
        self.assertEqual(got, [("chain/login", "m1")])

    def test_an_error_of_the_event_is_a_failed_script_with_its_cause(self):
        def boom(*a):
            raise self.flow.FlowError("the cause")
        self.refresh.merged_dev = boom
        streams = (io.TextIOWrapper(io.BytesIO()), io.TextIOWrapper(io.BytesIO()))
        with mock.patch.object(sys, "stdout", streams[0]), mock.patch.object(sys, "stderr", streams[1]):
            self.assertEqual(self.refresh.main(["merged-dev", "chain/login", "m1"]), 1)
            streams[1].flush()
            self.assertIn("mattrefresh: the cause", streams[1].buffer.getvalue().decode())


class MergedDevEndToEndTests(unittest.TestCase):
    """echo:merged-dev through the real trigger, `tests` and task store: a stale test makes one draft refresh without a
    tier, the same merge again makes no second one."""

    @classmethod
    def setUpClass(cls):
        from tests.test_tests import FAKE_ADAPTER
        cls.template = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.template.cleanup)
        repo = Path(cls.template.name).resolve() / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
            git(repo, "config", k, v)
        install(SOURCE, repo, ["matt-flow", "tests"])
        (repo / "_echo/config.json").write_text(json.dumps(
            {"tiers": {t: {"agent": "claude", "model": "m-" + t} for t in ("junior", "middle", "senior")}}),
            encoding="utf-8")
        adapters = repo / "echo-adapters"
        adapters.mkdir(exist_ok=True)
        (adapters / "fake.py").write_text(FAKE_ADAPTER, encoding="utf-8")
        (repo / "t.fake").write_text("t1\nt2\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "--no-verify", "-m", "echo")
        cls.installed = repo

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "repo"
        shutil.copytree(self.installed, self.repo)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("ECHO_")}
        self.env["FAKE_RUN_LOG"] = str(Path(tmp.name).resolve() / "runs.log")  # the fake adapter logs each call there

    def echo(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "_echo/echo.py", *args], cwd=self.repo, capture_output=True,
                              text=True, encoding="utf-8", env=self.env, timeout=120)

    def listed(self) -> list[dict]:
        return json.loads(self.echo("run", "tasks", "list", "--json").stdout)

    def test_a_merge_with_a_stale_test_drafts_one_refresh_and_not_a_second(self):
        r = self.echo("run", "tests", "run")  # measures both: fast
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        actuality = self.repo / ".git/echo-tests/actuality.json"
        actuality.write_text(json.dumps({"main": {"tests": {"fake:t1": 0.2, "fake:t2": 0.9}}}), encoding="utf-8")
        r = self.echo("trigger", "run", "echo:merged-dev", "--", "chain/login", "abc123")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        (task,) = self.listed()
        self.assertEqual((task["type"], task["status"]), ("tests-refresh", "draft"))  # never released by itself
        self.assertEqual(task["title"], "tests refresh: 1 test(s) at or below 0.5 on main")
        r = self.echo("trigger", "run", "echo:merged-dev", "--", "chain/other", "def456")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.listed()), 1)

    def test_all_above_the_line_makes_no_draft(self):
        r = self.echo("run", "tests", "run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        actuality = self.repo / ".git/echo-tests/actuality.json"
        actuality.write_text(json.dumps({"main": {"tests": {"fake:t1": 0.6, "fake:t2": 0.9}}}), encoding="utf-8")
        r = self.echo("trigger", "run", "echo:merged-dev", "--", "chain/login", "abc123")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.listed(), [])


class PlanModelTests(unittest.TestCase):
    """A plan names its unit and a model for every task; a project without the tiers cannot plan."""

    @classmethod
    def setUpClass(cls):  # the install is the same for every test: made once, copied into each test's folder
        cls.template = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.template.cleanup)
        repo = Path(cls.template.name).resolve() / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        install(SOURCE, repo, ["matt-flow"])
        cls.installed = repo

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        shutil.copytree(self.installed, self.repo)
        self.config({t: {"agent": "claude", "model": "m-" + t} for t in ("junior", "middle", "senior")})

    def config(self, tiers):
        (self.repo / "_echo/config.json").write_text(json.dumps({"tiers": tiers} if tiers else {}), encoding="utf-8")

    def plan(self, **over) -> subprocess.CompletedProcess:
        body = {"name": "p", "unit": "one result", "tasks": [{"key": "a", "title": "A", "tier": "junior", "body": "x"}]}
        body.update(over)
        (self.tmp / "plan.json").write_text(json.dumps(body), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in ("ECHO_ROOT", "ECHO_TASK_SCOPE")}
        return subprocess.run([sys.executable, "_echo/echo.py", "run", "mattflow", "plan", str(self.tmp / "plan.json")],
                              cwd=self.repo, capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)

    def tasks(self) -> list[dict]:
        env = {k: v for k, v in os.environ.items() if k not in ("ECHO_ROOT", "ECHO_TASK_SCOPE")}
        r = subprocess.run([sys.executable, "_echo/echo.py", "run", "tasks", "list", "--json"], cwd=self.repo,
                           capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)
        return json.loads(r.stdout)

    def refused(self, r, *words):
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        for w in words:
            self.assertIn(w, r.stderr)
        self.assertEqual(self.tasks(), [])  # nothing half made

    def test_a_plan_without_a_unit_is_refused(self):
        self.refused(self.plan(unit=""), "unit")
        self.refused(self.plan(unit=None), "unit")

    def test_a_task_without_a_tier_is_refused(self):
        self.refused(self.plan(tasks=[{"key": "a", "title": "A"}]), "needs a", "tier")

    def test_an_agent_without_a_model_is_no_model(self):
        self.refused(self.plan(tasks=[{"key": "a", "title": "A", "agent": "codex"}]), "tier")

    def test_an_unknown_tier_is_refused(self):
        self.refused(self.plan(tasks=[{"key": "a", "title": "A", "tier": "genius"}]), "genius")

    def test_a_config_without_tiers_is_refused_before_anything_is_made(self):
        self.config(None)
        self.refused(self.plan(), "no model tiers", "junior")

    def test_a_config_missing_a_tier_names_it(self):
        self.config({"junior": {"agent": "claude", "model": "haiku"}, "middle": {"agent": "claude"}})
        self.refused(self.plan(), "middle")

    def test_a_direct_agent_and_model_is_enough(self):
        r = self.plan(tasks=[{"key": "a", "title": "A", "agent": "codex", "model": "gpt-5"}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        work = self.tasks()[0]
        self.assertEqual(work["fields"]["agent"], "codex")
        self.assertNotIn("tier", work["fields"])

    def test_a_task_s_given_tests_are_its_field(self):
        r = self.plan(tasks=[{"key": "a", "title": "A", "tier": "junior", "tests": ["fake:b1", "fake:b2"]}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        work = next(t for t in self.tasks() if t["type"] == "work")
        self.assertEqual(work["fields"]["repair_tests"], ["fake:b1", "fake:b2"])

    def test_a_tier_with_an_agent_or_a_model_is_refused(self):
        for extra in ({"agent": "codex"}, {"model": "gpt-5"}, {"agent": "codex", "model": "gpt-5"}):
            self.refused(self.plan(tasks=[{"key": "a", "title": "A", "tier": "junior", **extra}]), "tier")

    def test_a_direct_pair_is_for_the_work_only_its_check_is_middle(self):
        r = self.plan(tasks=[{"key": "a", "title": "A", "agent": "codex", "model": "gpt-5"}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        work = next(t for t in self.tasks() if t["type"] == "work")
        check = next(t for t in self.tasks() if t["type"] == "owner-check")
        self.assertEqual((work["fields"]["agent"], work["fields"]["model"]), ("codex", "gpt-5"))
        self.assertEqual([check["fields"].get(k) for k in ("tier", "agent", "model")], ["middle", None, None])

    def test_the_owner_check_is_never_below_middle(self):
        r = self.plan(tasks=[{"key": "a", "title": "A", "tier": "junior"}, {"key": "b", "title": "B", "tier": "senior"}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        by_type = {}
        for t in self.tasks():
            by_type.setdefault(t["type"], []).append(t["fields"].get("tier"))
        self.assertEqual(by_type["work"], ["junior", "senior"])
        self.assertEqual(by_type["owner-check"], ["middle", "senior"])

    def test_the_unit_is_in_each_work_task(self):
        r = self.plan(unit="one result, one check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        work = next(t for t in self.tasks() if t["type"] == "work")
        self.assertEqual([s["text"] for s in self.show(work["id"])["sections"] if s["name"] == "unit"],
                         ["one result, one check"])

    def show(self, tid) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in ("ECHO_ROOT", "ECHO_TASK_SCOPE")}
        r = subprocess.run([sys.executable, "_echo/echo.py", "run", "tasks", "show", str(tid), "--json"], cwd=self.repo,
                           capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)
        return json.loads(r.stdout)


class OwnerCheckTierTests(unittest.TestCase):
    def setUp(self):
        self.flow = load_flow()

    def test_the_check_is_the_works_tier_but_at_least_middle(self):
        self.assertEqual([self.flow.check_tier(t) for t in ("junior", "middle", "senior")],
                         ["middle", "middle", "senior"])

    def test_the_owner_check_reviews_every_side_and_not_the_unit(self):
        work = {"id": 1, "title": "W", "fields": {"chain": "chain/x", "slot": "s"},
                "sections": [{"name": "unit", "text": "ONE-UNIT-TEXT"}]}
        text = self.flow.check_input({"id": 2, "fields": {}}, work)
        self.assertIn("from every side and put every problem on the table", text)
        self.assertNotIn("ONE-UNIT-TEXT", text)
        self.assertNotIn("unit", text)


class WorkInputTests(unittest.TestCase):
    def setUp(self):
        self.flow = load_flow()
        self.flow.has_tests = lambda: True

    def test_the_worker_is_told_to_work_as_a_mature_developer_and_nothing_of_test_speed(self):
        text = self.flow.work_input({"id": 1, "title": "W", "sections": []}, Path("s"), "task/1", "chain/x", "")
        self.assertIn("Work as a strong, mature developer", text)
        self.assertIn("understand the problem first, then solve its cause", text)
        self.assertIn("run tests lint", text)
        for gone in ("speed", "slow", "1.5s", "minutes"):
            self.assertNotIn(gone, text)


class FindingsModelTests(unittest.TestCase):
    """The model that filters the findings: the tier junior, or both of the two settings, never a hidden default."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.flow = load_flow()
        self.flow.root = lambda: Path(tmp.name)
        (Path(tmp.name) / "_echo").mkdir()
        (Path(tmp.name) / "_echo/config.json").write_text(json.dumps({"tiers": {
            "junior": {"agent": "codex", "model": "mini"}, "middle": {"agent": "claude", "model": "sonnet"},
            "senior": {"agent": "claude", "model": "opus"}}}), encoding="utf-8")

    def test_without_settings_the_tier_junior_filters(self):
        self.assertEqual(self.flow.findings_model({}), {"backend": "codex", "model": "mini"})

    def test_both_settings_override_the_tier(self):
        got = self.flow.findings_model({"findings_agent": "script", "findings_model": "pick.py"})
        self.assertEqual(got, {"backend": "script", "model": "pick.py"})

    def test_one_setting_alone_is_refused(self):
        for cfg in ({"findings_agent": "claude"}, {"findings_model": "haiku"}):
            with self.assertRaisesRegex(self.flow.FlowError, "alone"):
                self.flow.findings_model(cfg)


class ReleaseTests(unittest.TestCase):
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
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "repo"
        self.slot = str(self.root.parent / "repo.slots" / "1")
        self.task = {"id": 5, "type": "release", "status": "done", "deps": [], "sections": [],
                     "fields": {"slot": self.slot, "tier": "senior"}}
        self.others, self.version_code, self.conflicts, self.pushed = [], 0, [], [True]
        self.branch, self.listed, self.head, self.settings = "release/5", ["[1, 2, 3]"], "h1", {}
        self.unmeasured = "[]"  # `tests list --unmeasured`: the tests this clone never ran
        f.tasks = self.tasks
        f.config = lambda: self.settings
        f.root = lambda: self.root
        f.dev_branch = lambda: "develop"
        f.staging_branch = lambda: "main"
        f.has_tests = lambda: True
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

    def test_no_tests_bundle_is_never_green(self):
        self.flow.has_tests = lambda: False
        self.finish()
        self.assertIn("tests bundle is not installed", self.blocked())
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
        self.assertEqual((out["agent"], out["cwd"]), ("script", self.slot))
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
        self.assertIn(("field", "5", "start", '"h1"'), self.calls)
        self.assertIn(("field", "5", "test_count", "3"), self.calls)
        self.assertNotIn("list", [c[0] for c in self.calls])

    def test_prepare_refuses_a_runner_that_keeps_no_keys_before_taking_a_slot(self):
        self.flow.bundle_version = lambda cwd, name: 19 if name == "runner" else None
        with self.assertRaises(self.flow.FlowError) as e:
            self.flow.prepare_release({"task": self.task})
        self.assertIn("needs the runner bundle 20 or newer", str(e.exception))
        self.assertNotIn("slot_for", [c[0] for c in self.calls])

    def test_a_waits_note_of_an_older_matt_flow_goes(self):
        self.task["sections"] = [{"name": "waits", "text": "release #4 is blocked: finish-release 4"}]
        out = self.flow.prepare_release({"task": self.task})
        self.assertIn(("section", "5", "waits", "--remove"), self.calls)
        self.assertNotIn("finish-release 4", out["input"])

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


class ReleaseSelectionTests(unittest.TestCase):
    """The release's tests on the real tests bundle: the unmeasured ones first (else they count as very-slow), fast,
    medium and slow ones and every `staging` one, a very-slow one too; a very-slow one without the tag never; a red
    test stops the release before anything else runs."""

    @classmethod
    def setUpClass(cls):  # the install is the same for every test: made once, copied into each test's folder
        cls.template = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.template.cleanup)
        repo = Path(cls.template.name).resolve() / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
            git(repo, "config", k, v)
        install(SOURCE, repo, ["tests"])
        keep_guards(repo)
        adapters = repo / "echo-adapters"
        adapters.mkdir(exist_ok=True)
        (adapters / "fake.py").write_text(FAKE_ADAPTER, encoding="utf-8")
        (repo / "_echo/config.json").write_text(json.dumps({"tests": {"parallel": 0}}), encoding="utf-8")
        (repo / "base.fake").write_text("b1\nz1\ns1\nv1\nv2 staging\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "tests")
        cls.installed = repo

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = repo = self.tmp / "repo"
        shutil.copytree(self.installed, repo)
        seed_runs(repo, "b1", "z1", "s1", "v1")
        with (repo / ".git/echo-tests/runs.jsonl").open("a", encoding="utf-8") as f:  # v2 is very-slow as well
            f.write(json.dumps({"test": "fake:v2", "commit": "seed", "result": "passed", "seconds": 100.0,
                                "load": None, "multiplier": 1.0}) + "\n")
        self.run_log = self.tmp / "runs.log"
        self.environ = {"FAKE_RUN_LOG": str(self.run_log), "FAKE_FAIL_ONCE": str(self.tmp / "once")}
        self.flow = f = load_flow()
        self.calls = []
        f.root = lambda: repo
        f.config = lambda: {}
        f.tasks = lambda *a: self.calls.append(a)
        self.task = {"id": 5, "fields": {}, "sections": []}

    def release_tests(self) -> bool:
        env = {k: v for k, v in os.environ.items() if k not in ("ECHO_ROOT", "ECHO_TASK_SCOPE", "ECHO_TESTS_NOT")}
        with unittest.mock.patch.dict(os.environ, {**env, **self.environ}, clear=True):
            return self.flow.release_tests(self.task, self.repo)

    def ran(self) -> list[list[str]]:
        return [sorted(l.split()) for l in self.run_log.read_text(encoding="utf-8").splitlines() if l.strip()]

    def test_staging_tests_run_at_any_speed_untagged_very_slow_never(self):
        self.assertTrue(self.release_tests())
        self.assertEqual(self.ran(), [["b1", "s1", "z1"], ["v2"]])
        (gate,) = self.calls  # green: nothing sent back, what ran written down
        self.assertEqual(gate[:3], ("section", "5", "gate"))
        self.assertIn("4 test(s) ran", gate[3])

    def test_an_unmeasured_test_runs_first_and_is_not_left_out_as_very_slow(self):
        with (self.repo / "base.fake").open("a", encoding="utf-8") as f:
            f.write("n1\n")
        git(self.repo, "commit", "-q", "-am", "n1")
        self.assertTrue(self.release_tests())
        self.assertEqual(self.ran()[0], ["n1"])
        self.assertNotIn(["n1"], self.ran()[1:])
        self.assertEqual([c[2] for c in self.calls], ["gate"])

    def test_a_red_test_stops_the_release(self):
        self.environ["FAKE_FAIL"] = "s1"
        self.assertFalse(self.release_tests())
        self.assertEqual(self.ran(), [["b1", "s1", "z1"]])  # the staging ones wait for the red one's fix
        (section,) = [c for c in self.calls if c[:3] == ("section", "5", "tests")]
        self.assertIn("s1", section[3])
        self.assertIn(("move", "5", "repeat"), self.calls)


class ReleaseGitTests(unittest.TestCase):
    """release's staging step in real folders: the tested dev commit is merged into the staging branch where git
    allows it (the folder holding it, else the slot), the version made there, staging merged back into dev. The slot
    holds the release's branch release/5 made from dev; without origin dev is the local branch."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.main = main = Path(tmp.name).resolve() / "main"
        self.slot = Path(tmp.name).resolve() / "slot"
        main.mkdir()
        git(main, "init", "-q", "-b", "main")
        with open(main / ".git/config", "a", encoding="utf-8") as cfg:  # as three `git config` calls, no processes
            cfg.write("[user]\n\temail = t@t\n\tname = t\n[core]\n\tautocrlf = false\n")
        self.commit(main, "a.txt", "one\n")
        git(main, "branch", "dev")
        git(main, "worktree", "add", "-q", "-b", "release/5", str(self.slot), "dev")
        self.commit(self.slot, "dev.txt", "dev\n")
        self.flow = f = load_flow()
        self.calls, self.made, self.make_code = [], [], 0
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
        """Core's `version make` as echo's own new-version does it: a commit on the staging branch."""
        self.made.append((where, args))
        if self.make_code == 0:
            self.commit(where, "VERSION", "1.1.0\n")
            git(where, "tag", "v1.1.0")
        return types.SimpleNamespace(returncode=self.make_code, stdout="made 1.1.0" if not self.make_code else "",
                                     stderr="" if not self.make_code else "nothing to release")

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

    def test_a_failing_version_make_blocks_and_says_where_the_merge_is(self):
        self.make_code = 1
        with self.assertRaises(self.flow.FlowError) as e:
            self.stage()
        self.assertIn("version make", str(e.exception))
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


class OwnerCheckWordTests(unittest.TestCase):
    def test_no_human_check_is_left_outside_the_released_migrations(self):
        # allowed: released migrations (their own text), this task's migration (it retypes the old names) and this
        # file (the retype test names them)
        r = subprocess.run(["git", "grep", "-l", "-i", "-E", "human[ -]check", "--", "."], cwd=SOURCE,
                           capture_output=True, text=True, encoding="utf-8")
        self.assertIn(r.returncode, (0, 1), r.stderr)
        def released(f: str) -> bool:
            parts = f.removeprefix("_echo/").split("/")
            return parts[0] == "migrations" and parts[1][:1].isdigit()
        left = [f for f in r.stdout.split() if not (
            released(f) or f in ("migrations/unreleased/task-42.md", "tests/test_mattflow.py"))]
        self.assertEqual(left, [])


@tags("disk-low")  # reads the bundle's sources and its installed copies; no run
class NoSquashTests(unittest.TestCase):
    """matt-flow merges every PR with a merge commit: no `--squash` left in the bundle's sources, its installed copy or
    the executable `_echo/scripts/mattflow.py` install puts there (an old one would still squash)."""

    def test_no_squash_is_left_in_matt_flow(self):
        files = [SOURCE / "_echo" / "scripts" / "mattflow.py"]
        for d in (SOURCE / "bundles" / "matt-flow", SOURCE / "_echo" / "bundles" / "matt-flow"):
            files += [p for p in d.rglob("*") if p.is_file() and p.suffix in (".py", ".md", ".json")]
        hits = sorted(str(p.relative_to(SOURCE)) for p in files if p.is_file()
                      and "--squash" in p.read_text(encoding="utf-8", errors="replace"))
        self.assertEqual(hits, [])


class MattFlowPlanTests(unittest.TestCase):
    """`mattflow plan` alone: the tasks it makes, nothing runs (no origin, no runner); one install for the class."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        cls.repo = Path(tmp.name).resolve()
        git(cls.repo, "init", "-q", "-b", "main")
        install(SOURCE, cls.repo, ["matt-flow"])
        (cls.repo / "_echo/config.json").write_text(json.dumps({"tiers": {
            t: {"agent": "claude", "model": "m-" + t} for t in ("junior", "middle", "senior")}}), encoding="utf-8")

    def env(self) -> dict:
        return {k: v for k, v in os.environ.items() if k not in ("ECHO_ROOT", "ECHO_TASK_SCOPE")}

    def run_echo(self, *args) -> subprocess.CompletedProcess:
        r = subprocess.run([sys.executable, "_echo/echo.py", "run", *args], cwd=self.repo, capture_output=True,
                           text=True, encoding="utf-8", env=self.env(), timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def plan_calls(self, plan: dict) -> tuple[int, str, list]:
        """`mattflow.plan` with `tasks` replaced by a recorder (no task is made): (exit code, stderr, the calls)."""
        (self.repo / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        code = "\n".join([
            "import json, sys",
            "sys.path.insert(0, '_echo/scripts')",
            "import mattflow",
            "calls = []",
            "def tasks(*a):",
            "    calls.append(list(a))",
            "    return {'id': len(calls)}",
            "mattflow.tasks = tasks",
            "try:",
            "    mattflow.plan(mattflow.Path('plan.json'))",
            "except mattflow.FlowError as e:",
            "    print(e, file=sys.stderr)",
            "    sys.exit(1)",
            "print(json.dumps(calls))"])
        r = subprocess.run([sys.executable, "-c", code], cwd=self.repo, capture_output=True, text=True, timeout=120)
        return r.returncode, r.stderr, json.loads(r.stdout) if r.returncode == 0 else []

    def test_plan_makes_tasks_with_the_priority(self):
        plan = {"name": "p", "unit": "u", "priority": 2,
                "tasks": [{"key": "a", "title": "A", "tier": "middle", "body": "x", "priority": 5}]}
        (self.repo / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        made = json.loads(self.run_echo("mattflow", "plan", "plan.json").stdout)
        prio = {t["id"]: t["priority"] for t in json.loads(self.run_echo("tasks", "list", "--json").stdout)}
        self.assertEqual(prio, {1: 5, 2: 5, 3: 5, **dict.fromkeys(  # the chain's last four: the highest
            (made["end"], made["merge"], made["post_merge"], made["land"]), 5)})

    def priorities(self, plan: dict) -> dict:
        """title -> the priority field the plan gives it (None: no field), without making any task."""
        plan = {"unit": "u", **plan, "tasks": [{"tier": "middle", **t} for t in plan["tasks"]]}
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
                {"key": "a", "title": "A", "tier": "middle", "priority": bad}]})
            self.assertEqual(code, 1)
            self.assertIn("priority must be an integer from -10 to 10", err)
            self.assertEqual(calls, [])  # refused before any task is made


class MattFlowKeysTests(unittest.TestCase):
    """The key `dev` of matt-flow's tasks.d, as the runner's take() keeps it (test_exclusion's Probe: it launches
    nothing): a chain's merge-dev, post-merge-tests and land hold it in a row, a red round back to merge-dev too; the
    next chain's merge-dev and a release wait; a release holds `dev` and `staging`, blocked too."""

    @classmethod
    def setUpClass(cls):  # one install, copied into each test's folder; its scripts imported here
        cls.template = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.template.cleanup)
        repo = Path(cls.template.name).resolve() / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        install(SOURCE, repo, ["matt-flow", "runner"])
        config = repo / "_echo/config.json"
        cfg = json.loads(config.read_text(encoding="utf-8")) if config.exists() else {}
        cfg["tiers"] = {t: {"agent": "script", "model": "agent.py"} for t in ("junior", "middle", "senior")}
        config.write_text(json.dumps(cfg), encoding="utf-8")
        cls.installed = repo
        sys.path.insert(0, str(repo / "_echo/scripts"))
        cls.addClassCleanup(sys.path.remove, str(repo / "_echo/scripts"))
        from runner_lib.loop import Runner
        from tasks_lib.store import Store

        class Probe(Runner):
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
        self.store = self.Store(self.repo)
        self.addCleanup(self.store.db.close)
        self.runner = self.Probe(self.repo, self.store, {"threads": 4}, out=open(os.devnull, "w"))
        self.addCleanup(self.runner.out.close)
        self.runner.taken = []

    def add(self, title, type_, deps=(), **fields) -> int:
        if type_ not in self.store.workflow.own_model:
            fields = {"tier": "senior", **fields}
        return self.store.add(title, type_, deps=deps, fields=fields)

    def chain(self, name) -> tuple[int, int, int, int]:
        """chain-end, merge-dev, post-merge-tests, land, as `mattflow plan` makes them after the work; released."""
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
        for run in self.runner.db.open_runs():
            if run["task"] == tid:
                self.runner.db.end_run(run["id"], "ended", 0)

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


class ReshapeTests(unittest.TestCase):
    """`mattflow reshape`: a chain planned before matt-flow 39 (work, tests, owner check) turned round to work, owner
    check, tests: the same graph a plan makes now; a tests task done while its check is not runs again."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        git(self.repo, "init", "-q", "-b", "main")
        install(SOURCE, self.repo, ["matt-flow"])
        (self.repo / "_echo/config.json").write_text(json.dumps({"tiers": {
            t: {"agent": "claude", "model": "m-" + t} for t in ("junior", "middle", "senior")}}), encoding="utf-8")

    def run_echo(self, *args) -> str:
        env = {k: v for k, v in os.environ.items() if k not in ("ECHO_ROOT", "ECHO_TASK_SCOPE")}
        r = subprocess.run([sys.executable, "_echo/echo.py", "run", *args], cwd=self.repo, capture_output=True,
                           text=True, encoding="utf-8", env=env, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def task(self, tid: int) -> dict:
        return json.loads(self.run_echo("tasks", "show", str(tid), "--json"))

    def test_an_old_chain_is_turned_round_and_its_tests_wait_for_the_check(self):
        (self.repo / "plan.json").write_text(json.dumps({"name": "login", "unit": "u", "tasks": [
            {"key": "api", "title": "Login API", "tier": "middle"},
            {"key": "form", "title": "Login form", "tier": "junior", "after": ["api"]}]}), encoding="utf-8")
        made = json.loads(self.run_echo("mattflow", "plan", "plan.json"))
        self.assertEqual(made["tasks"], {"api": {"work": 1, "check": 2, "tests": 3},
                                         "form": {"work": 4, "check": 5, "tests": 6}})
        new = {t: self.task(t)["deps"] for t in range(1, 8)}
        # the graph matt-flow 38 planned: work -> tests -> check; what came after waited for the check
        for w, h, ts in ((1, 2, 3), (4, 5, 6)):
            for args in ((h, w, "--remove"), (ts, h, "--remove"), (ts, w), (h, ts)):
                self.run_echo("tasks", "dep", *map(str, args))
            for t in (w, ts):
                self.run_echo("tasks", "field", str(t), "check", "--remove")
        for args in ((4, 3, "--remove"), (4, 2), (7, 3, "--remove"), (7, 6, "--remove"), (7, 2), (7, 5)):
            self.run_echo("tasks", "dep", *map(str, args))
        self.assertEqual([self.task(t)["deps"] for t in (2, 3, 4, 7)], [[3], [1], [2], [2, 5]])
        self.run_echo("tasks", "release", "7")
        for t in (1, 3):  # the api's work handed in and its tests passed; its check had not run yet
            for to in ("work", "done"):
                self.run_echo("tasks", "move", str(t), to)

        out = self.run_echo("mattflow", "reshape")
        self.assertIn("#1: owner check #2, then tests #3 (open again)", out)
        self.assertIn("#4: owner check #5, then tests #6", out)
        self.assertEqual({t: self.task(t)["deps"] for t in range(1, 8)}, new)
        self.assertEqual([self.task(t)["fields"]["check"] for t in (1, 3, 4, 6)], [2, 2, 5, 5])
        self.assertEqual([self.task(t)["status"] for t in (1, 2, 3)], ["done", "open", "open"])
        chain = next(c for c in json.loads(self.run_echo("tasks", "chains", "--json")) if c["root"] == 7)
        self.assertEqual(chain["mode"], "static")  # static again after the rewiring
        self.assertIn("no chain of the old shape", self.run_echo("mattflow", "reshape"))  # once is enough

    def test_an_old_merge_into_dev_becomes_merge_dev_post_merge_tests_and_land(self):
        (self.repo / "plan.json").write_text(json.dumps({"name": "login", "title": "Login", "unit": "u", "priority": 2,
                                                         "tasks": [{"key": "api", "title": "Login API",
                                                                    "tier": "middle"}]}), encoding="utf-8")
        made = json.loads(self.run_echo("mattflow", "plan", "plan.json"))
        merge, tested, land = made["merge"], made["post_merge"], made["land"]
        new = {t: self.task(t)["deps"] for t in (tested, land)}
        # the graph planned before the split: merge-dev heads the chain, it tests and lands in its own finish
        self.run_echo("tasks", "dep", str(land), str(tested), "--remove")
        self.run_echo("tasks", "dep", str(tested), str(merge), "--remove")
        for name in ("post_merge", "land"):
            self.run_echo("tasks", "field", str(merge), name, "--remove")
        for t in (tested, land):
            self.run_echo("tasks", "move", str(t), "dropped", "--reason", "planned before the split")
        self.run_echo("tasks", "release", str(merge), "--suspended")

        out = self.run_echo("mattflow", "reshape")
        m = self.task(merge)
        tested2, land2 = m["fields"]["post_merge"], m["fields"]["land"]
        self.assertIn(f"#{merge}: merge-dev, then tests after the merge #{tested2}, then land #{land2}", out)
        self.assertEqual([self.task(tested2)["deps"], self.task(land2)["deps"]], [[merge], [tested2]])
        for t, kind, title in ((tested2, "post-merge-tests", "Tests after the merge: Login"), (land2, "land",
                                                                                         "Land: Login")):
            got = self.task(t)
            self.assertEqual((got["type"], got["title"], got["status"]), (kind, title, "open"))
            self.assertEqual({k: got["fields"].get(k) for k in ("chain", "merge", "priority")},
                             {"chain": "chain/login", "merge": merge, "priority": 2})
        self.assertEqual(new[tested], [merge])  # the graph a plan makes
        (chain,) = json.loads(self.run_echo("tasks", "chains", "--json"))
        self.assertEqual((chain["root"], chain["mode"], chain["suspended"]), (land2, "static", True))  # it heads it
        self.assertIn(merge, chain["tasks"])
        self.assertIn("no chain of the old shape", self.run_echo("mattflow", "reshape"))  # once is enough


if __name__ == "__main__":
    unittest.main()
