import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from echo_lib.install import install
from tests.helpers import git

SOURCE = Path(__file__).resolve().parent.parent


def migration_note() -> str:
    """The owner-check migration note, wherever the release put it."""
    return sorted(SOURCE.glob("migrations/*/task-77.md"))[0].read_text(encoding="utf-8")


def migration_types() -> tuple[str, str]:
    """(old, new) task type names from the note."""
    found = re.findall(r"--type\s+([a-z-]+)", migration_note())
    old, new = found[0], found[1]
    assert old != new, "the migration note must name the old and the new type"
    return old, new


def migration_statuses() -> list[str]:
    """The statuses the note's retype command lists."""
    return re.findall(r"--status\s+([a-z-]+)", migration_note())

# gh stand-in: keeps PRs in a state file; `pr merge` really squashes the branch into its base on origin.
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
    print(json.dumps({"state": pr["state"]}))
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
    g("checkout", "-q", "-B", base, "origin/" + base)
    g("merge", "-q", "--squash", "origin/" + head)
    g("commit", "-q", "-m", "merge " + head)
    g("push", "-q", "origin", base)
    state[head]["state"] = "MERGED"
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
def tasks(*a):
    r = subprocess.run([sys.executable, "_echo/echo.py", "run", "tasks", *a], capture_output=True, text=True,
                       encoding="utf-8")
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
            commit("t.fake", "t1\\nv1")  # no speed tags: v1's first run measures it very-slow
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
elif t["type"] == "chain-end" and os.environ.get("FAKE_SLOW_CHAIN"):
    if "took over" in prompt and os.path.exists(os.environ["FAKE_SLOW_CHAIN"]):  # made its tests faster
        os.remove(os.environ["FAKE_SLOW_CHAIN"])
    commit("end.txt", "together")  # new code: the chain's tests run again on it
elif t["type"] == "owner-check":
    first = t["fields"].get("rounds", 0) == 0 and "Login API" in t["title"]
    tasks("section", tid, "opinion", "CHANGES\\nI'd rather name the handler login." if first else "OK")
tasks("move", tid, "done")
"""

# Cheap-model stand-in for choosing findings: keeps the first one.
PICK = """import os, sys
if os.listdir("."):  # the picker runs in an empty folder, away from the project
    sys.exit(1)
print(sys.stdin.read().split("<notes>\\n")[1].split("- ")[1].splitlines()[0])
"""


class MattFlowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.origin = self.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
            git(self.repo, "config", k, v)
        install(SOURCE, self.repo, ["matt-flow", "runner"])
        (self.tmp / "agent.py").write_text(FAKE_AGENT, encoding="utf-8")
        (self.tmp / "pick.py").write_text(PICK, encoding="utf-8")
        (self.repo / "_echo/config.json").write_text(json.dumps({
            "slots": 3, "pr": {"gh_user": "owner"},
            "tiers": {t: {"agent": "script", "model": str(self.tmp / "agent.py")} for t in ("junior", "middle", "senior")},
            "runner": {"poll_seconds": 0.2},
            "mattflow": {"findings_agent": "script", "findings_model": str(self.tmp / "pick.py")}}), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "echo")
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "push", "-q", "-u", "origin", "main")
        git(self.repo, "remote", "set-head", "origin", "main")
        self.clone = self.tmp / "clone"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.clone)], check=True)
        for k, v in (("user.email", "t@t"), ("user.name", "t")):
            git(self.clone, "config", k, v)
        (self.tmp / "gh.py").write_text(FAKE_GH, encoding="utf-8")
        self.agent_log = self.tmp / "agent.jsonl"
        self.gh_log = self.tmp / "gh.jsonl"

    def env(self) -> dict:
        e = {**os.environ, "AGENT_LOG": str(self.agent_log), "ECHO_GH": str(self.tmp / "gh.py"),
             "FAKE_GH_LOG": str(self.gh_log), "FAKE_GH_STATE": str(self.tmp / "gh.json"),
             "FAKE_GH_CLONE": str(self.clone)}
        for k in ("ECHO_ROOT", "ECHO_TASK_SCOPE", "ECHO_PR_BASE", "ECHO_TESTS_NOT", "ECHO_TESTS_LABEL"):
            e.pop(k, None)  # a pipeline running these tests sets them for its own repo
        return e

    def run_echo(self, *args) -> str:
        r = subprocess.run([sys.executable, "_echo/echo.py", "run", *args], cwd=self.repo, capture_output=True,
                           text=True, encoding="utf-8", env=self.env(), timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def task(self, tid: int) -> dict:
        return json.loads(self.run_echo("tasks", "show", str(tid), "--json"))

    def old_work_with_pr(self) -> tuple[int, str]:
        """A done work task with a real open PR into chain/old; returns (its id, the base branch)."""
        wid = json.loads(self.run_echo("tasks", "add", "Old work", "--type", "work", "--tier", "middle",
                                       "--field", "chain=chain/old", "--json"))["id"]
        base, head = "chain/old", f"task/{wid}"
        wt = self.tmp / "wt"
        git(self.repo, "worktree", "add", "-q", "-b", base, str(wt), "main")
        self.addCleanup(git, self.repo, "worktree", "remove", "--force", str(wt))
        (wt / "change.txt").write_text("change\n", encoding="utf-8")
        git(wt, "add", "change.txt")
        git(wt, "commit", "-q", "-m", "change")
        git(wt, "checkout", "-q", "-b", head)
        (wt / "check.txt").write_text("check\n", encoding="utf-8")
        git(wt, "add", "check.txt")
        git(wt, "commit", "-q", "-m", "check")
        subprocess.run(["git", "-C", str(self.repo), "push", "-q", "origin", base, head], check=True,
                       capture_output=True, env={**os.environ, "ECHO_PR_PUSH": "1"})  # as `pr open` pushes
        url = f"https://example.test/pr/{head}"
        self.run_echo("tasks", "field", str(wid), "pr", json.dumps(url))
        (self.tmp / "gh.json").write_text(json.dumps({head: {"url": url, "base": base, "state": "OPEN"}}),
                                          encoding="utf-8")
        for status in ("open", "work", "done"):
            self.run_echo("tasks", "move", str(wid), status)
        return wid, base

    def test_chain_from_plan_to_main(self):
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "login", "title": "Login", "unit": "one endpoint or form", "tasks": [
            {"key": "form", "title": "Login form", "tier": "junior", "body": "A form that posts.", "after": ["api"]},
            {"key": "api", "title": "Login API", "tier": "middle", "body": "POST /login.",
             "test_wishes": "An empty password."},
        ]}), encoding="utf-8")
        made = json.loads(self.run_echo("mattflow", "plan", str(plan)))
        self.assertEqual(made["tasks"], {"api": {"work": 1, "tests": 2, "check": 3},
                                         "form": {"work": 4, "tests": 5, "check": 6}})
        self.assertEqual((made["chain"], made["end"]), ("chain/login", 7))
        self.assertNotIn("slow", made)  # no tests-slow task: slow tests run at release
        self.assertEqual([self.task(t)["deps"] for t in (2, 3, 4, 7)], [[1], [2], [3], [3, 6]])
        self.assertEqual((self.task(3)["type"], self.task(3)["title"]), ("owner-check", "Owner check: Login API"))
        self.assertEqual(self.task(3)["fields"]["ttl"], "5m")
        self.assertEqual([self.task(t)["fields"]["tier"] for t in (1, 3, 4, 6, 7)],
                         ["middle", "middle", "junior", "middle", "senior"])  # a check: its work's tier, not below
        # middle; the chain-end: the plan's tier, here the default senior
        self.assertEqual([k for k in ("tier", "agent", "model") if k in self.task(2)["fields"]],
                         [])  # the tests task brings its own model: no faked fields
        for t in (1, 4, 7):  # the unit goes into each work task and the chain's end
            self.assertEqual([x["text"] for x in self.task(t)["sections"] if x["name"] == "unit"],
                             ["one endpoint or form"])
        self.assertEqual([self.task(t)["type"] for t in (3, 6)], ["owner-check", "owner-check"])
        self.run_echo("tasks", "section", "1", "human check", "an old note")  # a chain planned before the rename
        self.run_echo("tasks", "release", "7")
        log = self.run_echo("runner", "start", "--once")

        statuses = {t: self.task(t)["status"] for t in range(1, 8)}
        self.assertEqual(statuses, dict.fromkeys(range(1, 8), "done"), log)
        calls = [json.loads(l) for l in self.agent_log.read_text(encoding="utf-8").splitlines()]
        # the tests (2, 5) run no model
        self.assertEqual([(c["task"], c["resume"]) for c in calls],
                         [(1, False), (1, True), (3, False), (1, True), (3, False), (4, False), (4, True),
                          (6, False), (7, False)])
        w1 = [c for c in calls if c["task"] == 1]
        self.assertIn("An empty password.", w1[1]["prompt"])
        self.assertIn("I'd rather name the handler login.", w1[2]["prompt"])
        self.assertEqual(len({c["cwd"] for c in w1}), 1)  # the same slot all along
        self.assertIn("the session cache is global", calls[5]["prompt"])
        self.assertIn(".gitignore", calls[6]["prompt"])  # the uncommitted file went back to the agent
        self.assertNotIn("commit", [s["name"] for s in self.task(4)["sections"]])  # and the note went once it passed
        for c in calls:
            if c["type"] == "work":
                for word in ("critic", "review", "acceptance"):
                    self.assertNotIn(word, c["prompt"].lower())
        self.assertIn("Do not run the tests", calls[0]["prompt"])

        gh = [json.loads(l) for l in self.gh_log.read_text(encoding="utf-8").splitlines()]
        creates = [(a[a.index("--head") + 1], a[a.index("--base") + 1]) for a in gh if a[:2] == ["pr", "create"]]
        self.assertEqual(creates, [("task/1", "chain/login"), ("task/4", "chain/login"), ("chain/login", "main")])
        self.assertEqual(len([a for a in gh if a[:2] == ["pr", "merge"]]), 2)
        tokens = Path(str(self.gh_log) + ".tokens").read_text(encoding="utf-8").splitlines()
        self.assertEqual(set(map(json.loads, tokens)), {"tok-owner"})  # pr view, create, merge: as the project's account
        files = subprocess.run(["git", "-C", str(self.origin), "ls-tree", "--name-only", "chain/login"],
                               capture_output=True, text=True).stdout.split()
        self.assertTrue({"task1.txt", "test_task1.txt", "task4.txt"} <= set(files))
        self.assertEqual(self.task(3)["fields"]["rounds"], 2)
        self.assertEqual(self.task(1)["fields"]["merged"], True)
        self.assertEqual(self.task(4)["fields"]["merged"], True)  # the OK check merged its work too
        self.assertIn("owner notes", [s["name"] for s in self.task(1)["sections"]])  # the check's notes
        self.assertNotIn("human check", [s["name"] for s in self.task(1)["sections"]])  # the old heading went

    def test_migration_retypes_an_open_check_task(self):
        old, new = migration_types()
        statuses = migration_statuses()
        self.assertTrue({"draft", "open", "work", "repeat", "blocked"} <= set(statuses), statuses)
        wid, base = self.old_work_with_pr()
        cid = json.loads(self.run_echo("tasks", "add", "Old check", "--type", old, "--field", f"work={wid}",
                                       "--tier", "middle", "--dep", str(wid), "--json"))["id"]
        self.run_echo("tasks", "move", str(cid), "open")  # a check left open before the rename
        done = json.loads(self.run_echo("tasks", "add", "Old finished check", "--type", old, "--tier", "middle",
                                        "--json"))["id"]
        for status in ("open", "work", "done"):
            self.run_echo("tasks", "move", str(done), status)
        # the note's own command, statuses included: only the open ones are retyped
        listed = json.loads(self.run_echo("tasks", "list", "--type", old, *[a for s in statuses for a in
                                                                          ("--status", s)], "--json"))
        self.assertEqual([t["id"] for t in listed], [cid])
        for t in listed:
            self.run_echo("tasks", "edit", str(t["id"]), "--type", new)
        self.assertEqual(self.task(cid)["type"], new)
        self.assertEqual(self.task(done)["type"], old)  # finished history is not rewritten
        log = self.run_echo("runner", "start", "--once")
        self.assertEqual(self.task(cid)["status"], "done", log)
        self.assertEqual(self.task(wid)["fields"]["merged"], True)  # OK: the check merged the work's PR
        files = subprocess.run(["git", "-C", str(self.origin), "ls-tree", "--name-only", base],
                               capture_output=True, text=True).stdout.split()
        self.assertIn("check.txt", files)  # the PR was really merged

    def test_an_old_check_runs_through_the_alias(self):
        old, _ = migration_types()
        wid, base = self.old_work_with_pr()
        cid = json.loads(self.run_echo("tasks", "add", "Old check", "--type", old, "--field", f"work={wid}",
                                       "--tier", "middle", "--dep", str(wid), "--json"))["id"]
        self.run_echo("tasks", "move", str(cid), "open")  # not retyped: the alias must carry it
        log = self.run_echo("runner", "start", "--once")
        self.assertEqual(self.task(cid)["status"], "done", log)
        self.assertEqual(self.task(wid)["fields"]["merged"], True)
        files = subprocess.run(["git", "-C", str(self.origin), "ls-tree", "--name-only", base],
                               capture_output=True, text=True).stdout.split()
        self.assertIn("check.txt", files)


# Tests are lines `ID TAG ...` in *.fake files; ids in FAKE_FAIL always fail, the id in the file FAKE_FAIL_ONCE once;
# FAKE_SLEEP=id=N,... sleeps that long on them; each reports the seconds of SECONDS (its measured speed). On a chain's
# branch only: ids in FAKE_FAIL_CHAIN fail, the id in the file FAKE_SLOW_CHAIN sleeps 30s.
FAKE_ADAPTER = """import json, os, subprocess, sys, time
from pathlib import Path
files = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.fake"],
                       capture_output=True, text=True).stdout.split()
if sys.argv[1] == "list":
    items = []
    for f in files:
        for line in Path(f).read_text().splitlines():
            if line.strip():
                tid, *tags = line.split()
                items.append({"id": tid, "file": f, "tags": tags})
    print(json.dumps(items))
else:
    ids = Path(sys.argv[2]).read_text().split()
    with open(os.environ["FAKE_RUN_LOG"], "a") as f:
        f.write(" ".join(ids) + "\\n")
    for x in os.environ.get("FAKE_SLEEP", "").split(","):
        if x and x.split("=")[0] in ids:
            time.sleep(float(x.split("=")[1]))
    fail = os.environ.get("FAKE_FAIL", "").split(",")
    head = subprocess.run(["git", "symbolic-ref", "--short", "-q", "HEAD"], capture_output=True, text=True).stdout
    if head.startswith("chain/"):
        fail += os.environ.get("FAKE_FAIL_CHAIN", "").split(",")
        slow = Path(os.environ.get("FAKE_SLOW_CHAIN") or "-")
        if slow.is_file() and slow.read_text().strip() in ids:
            time.sleep(30)
    once = Path(os.environ["FAKE_FAIL_ONCE"])
    if once.exists() and once.read_text().strip() in ids:
        fail.append(once.read_text().strip())
        once.unlink()
    report = {i: {"result": "failed" if i in fail else "passed", "seconds": SECONDS.get(i, 0.1)} for i in ids}
    report["_groups"] = {i: 0.1 for i in report}  # each test its own group (its id), with a wall time
    Path(sys.argv[3]).write_text(json.dumps(report))
"""
SECONDS = {"b1": 0.1, "f1": 0.1, "t1": 0.1, "z1": 2.0, "s1": 10.0, "v1": 100.0}  # fast x3, medium, slow, very-slow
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


class TestsBundleChain(MattFlowTests):
    """The chain with the tests bundle: the tests run as tasks, never in the agents' sessions. No tests of its own:
    each chain below is its own class, so its own group (a long one each; groups run in parallel)."""

    def setUp(self):
        super().setUp()
        install(SOURCE, self.repo, ["tests"])
        adapters = self.repo / "_echo/scripts/test-adapters"
        adapters.mkdir(exist_ok=True)
        (adapters / "fake.py").write_text(FAKE_ADAPTER, encoding="utf-8")
        (self.repo / "base.fake").write_text("b1\ns1\n", encoding="utf-8")
        seed_runs(self.repo, "b1", "s1")
        config = self.repo / "_echo/config.json"
        cfg = json.loads(config.read_text(encoding="utf-8"))
        cfg["tests"] = {"parallel": 0}  # one folder: the run log in a fixed order
        config.write_text(json.dumps(cfg), encoding="utf-8")
        git(self.repo, "add", "-A")
        r = subprocess.run(["git", "commit", "-q", "-m", "tests"], cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        git(self.repo, "push", "-q", "origin", "main")
        self.run_log = self.tmp / "runs.log"
        (self.tmp / "once").write_text("t1", encoding="utf-8")

    def env(self) -> dict:
        return {**super().env(), "FAKE_RUN_LOG": str(self.run_log), "FAKE_FAIL": "s1",
                "FAKE_FAIL_ONCE": str(self.tmp / "once"), **getattr(self, "extra_env", {})}

    # covered without the tests bundle
    test_chain_from_plan_to_main = test_migration_retypes_an_open_check_task = None
    test_an_old_check_runs_through_the_alias = None

    def plan_one(self) -> dict:
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "t", "unit": "u", "tasks": [{"key": "a", "title": "Tested",
                                                                    "tier": "middle", "body": "x"}]}),
                        encoding="utf-8")
        return json.loads(self.run_echo("mattflow", "plan", str(plan)))



class MattFlowTestsTests(TestsBundleChain):
    def test_tests_run_as_tasks(self):
        """A chain planned before the hand-in: its tests-slow task still runs, its failures reach the chain-end."""
        made = self.plan_one()
        self.assertEqual((made["tasks"]["a"], made["end"]), ({"work": 1, "tests": 2, "check": 3}, 4))
        slow = json.loads(self.run_echo("tasks", "add", "Slow tests: t", "--type", "tests-slow", "--label", "chain:t",
                                        "--field", "chain=chain/t", "--dep", "3", "--json"))["id"]
        self.assertEqual(slow, 5)
        self.run_echo("tasks", "dep", "4", "5")
        self.run_echo("tasks", "release", "4")
        log = self.run_echo("runner", "start", "--once")

        self.assertEqual({t: self.task(t)["status"] for t in range(1, 6)}, dict.fromkeys(range(1, 6), "done"), log)
        calls = [json.loads(l) for l in self.agent_log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(c["task"], c["resume"]) for c in calls], [(1, False), (1, True), (3, False), (4, False)])
        self.assertIn("The tests of your task fail", calls[1]["prompt"])  # red: back to the same session
        self.assertIn("t1", calls[1]["prompt"])
        self.assertIn("slow tests", calls[3]["prompt"])  # the slow failure went to the chain's last agent
        self.assertIn("s1", calls[3]["prompt"])
        # the task's tests twice (red, green; its very-slow one too), the project's but slow once, the chain's slow
        self.assertEqual(self.run_log.read_text(encoding="utf-8").split("\n")[:-1], ["t1 v1", "t1 v1", "b1", "s1"])
        self.assertEqual(self.task(2)["fields"]["rounds"], 1)
        self.assertNotIn("tests", [s["name"] for s in self.task(1)["sections"]])
        costs = [s["text"] for s in self.task(1)["sections"] if s["name"] == "group cost"]
        self.assertEqual(len(costs), 1)
        self.assertIn("group t1: ", costs[0])  # the work's own group, a note and not red
        self.assertNotIn("group b1:", costs[0])  # the project's tests ran too, but their numbers are not its
        gh = [json.loads(l) for l in self.gh_log.read_text(encoding="utf-8").splitlines()]
        creates = [(a[a.index("--head") + 1], a[a.index("--base") + 1]) for a in gh if a[:2] == ["pr", "create"]]
        self.assertEqual(creates, [("task/1", "chain/t"), ("chain/t", "main")])
        self.assertEqual(json.loads(self.run_echo("problems", "list", "--json")), [])



class PickTests(TestsBundleChain):
    def test_project_tests_over_the_budget_the_agent_picks(self):
        (self.tmp / "once").unlink()
        (self.repo / "base.fake").write_text("b1\nz1\ns1\n", encoding="utf-8")
        seed_runs(self.repo, "z1")
        config = self.repo / "_echo/config.json"
        cfg = json.loads(config.read_text(encoding="utf-8"))
        cfg["mattflow"].update(budget=4, budget_pick=60, budget_end=4)
        config.write_text(json.dumps(cfg), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "budget")
        git(self.repo, "push", "-q", "origin", "main")
        self.extra_env = {"FAKE_SLEEP": "z1=30", "FAKE_FAIL": ""}
        self.plan_one()
        self.run_echo("tasks", "release", "4")
        log = self.run_echo("runner", "start", "--once")

        self.assertEqual({t: self.task(t)["status"] for t in range(1, 5)}, dict.fromkeys(range(1, 5), "done"), log)
        calls = [json.loads(l) for l in self.agent_log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(c["task"], c["resume"]) for c in calls], [(1, False), (1, True), (3, False), (4, False)])
        self.assertIn("took over 4s and were killed; that is not your fault", calls[1]["prompt"])
        self.assertEqual(self.task(1)["fields"]["tests_pick"], ["fake:b1"])
        self.assertNotIn("pick tests", [s["name"] for s in self.task(1)["sections"]])
        # the task's tests; the project's (killed in z1); the picked one; no slow ones in the chain (the chain-end's
        # filler may try z1, killed by its window)
        runs = self.run_log.read_text(encoding="utf-8").split("\n")[:-1]
        self.assertEqual(runs[:3], ["t1 v1", "b1 z1", "b1"])
        self.assertNotIn("s1", " ".join(runs))



class HandInTests(TestsBundleChain):
    def test_chain_end_runs_fast_and_medium_then_the_filler(self):
        """The hand-in into dev: the chain's tests but slow within budget_end (over it: back to the agent), then the
        filler; a filler failure is a draft labelled with the chain, never red, and the PR into dev opens."""
        (self.tmp / "once").unlink()
        (self.repo / "base.fake").write_text("b1\nf1\ns1\n", encoding="utf-8")
        seed_runs(self.repo, "f1")
        config = self.repo / "_echo/config.json"
        cfg = json.loads(config.read_text(encoding="utf-8"))
        cfg["mattflow"].update(budget_end=8)
        config.write_text(json.dumps(cfg), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "end budget")
        git(self.repo, "push", "-q", "origin", "main")
        (self.tmp / "slow").write_text("t1", encoding="utf-8")
        self.extra_env = {"FAKE_FAIL_CHAIN": "f1", "FAKE_SLOW_CHAIN": str(self.tmp / "slow")}
        made = self.plan_one()
        self.assertEqual(self.task(made["end"])["deps"], [3])  # after the owner check, no tests-slow
        self.run_echo("tasks", "release", "4")
        log = self.run_echo("runner", "start", "--once")

        self.assertEqual({t: self.task(t)["status"] for t in range(1, 5)}, dict.fromkeys(range(1, 5), "done"), log)
        calls = [json.loads(l) for l in self.agent_log.read_text(encoding="utf-8").splitlines()]
        # the work's tests pass at once (no red round); the chain-end goes back once, over the budget
        self.assertEqual([(c["task"], c["resume"]) for c in calls], [(1, False), (3, False), (4, False), (4, True)])
        self.assertIn("fast and medium", calls[2]["prompt"])
        self.assertNotIn("slow tests", calls[2]["prompt"])
        self.assertIn("took over 8s together and were killed", calls[3]["prompt"])  # over: back to make them faster
        runs = self.run_log.read_text(encoding="utf-8").split("\n")[:-1]
        self.assertNotIn("s1", " ".join(runs))  # slow tests run at release, not here
        self.assertNotIn("v1", " ".join(runs[2:]))  # very-slow: only the work's own run
        end = self.task(4)
        filler = [x["text"] for x in end["sections"] if x["name"] == "filler"]
        self.assertEqual(len(filler), 1, end["sections"])
        self.assertIn("filler failed: fake:f1", filler[0])
        drafts = [t for t in json.loads(self.run_echo("tasks", "list", "--label", "chain:t", "--json"))
                  if t["title"] == "fix test fake:f1"]
        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0]["status"], "draft")
        self.assertIn("tests", drafts[0]["labels"])
        self.assertEqual(self.task(drafts[0]["id"])["fields"]["tier"], "middle")
        tip = subprocess.run(["git", "-C", str(self.origin), "rev-parse", "chain/t"], capture_output=True,
                             text=True).stdout.strip()
        self.assertIn(f"at commit {tip}", next(x["text"] for x in self.task(drafts[0]["id"])["sections"]
                                               if x["name"] == "description"))  # the commit it failed on
        self.assertNotIn("tests", [x["name"] for x in end["sections"]])  # the red note went once green
        gh = [json.loads(l) for l in self.gh_log.read_text(encoding="utf-8").splitlines()]
        creates = [(a[a.index("--head") + 1], a[a.index("--base") + 1]) for a in gh if a[:2] == ["pr", "create"]]
        self.assertEqual(creates, [("task/1", "chain/t"), ("chain/t", "main")])


class RenameTests(unittest.TestCase):
    """The owner-check rename: its old name survives in prose only in migrations and the release-flow history line."""

    def test_old_check_type_is_an_alias_for_one_version(self):
        old, new = migration_types()
        types = json.loads((SOURCE / "bundles/matt-flow/files/scripts/tasks.d/matt-flow.json")
                           .read_text(encoding="utf-8"))["types"]
        self.assertEqual(types.get(old), types.get(new))
        script = (SOURCE / "bundles/matt-flow/files/scripts/mattflow.py").read_text(encoding="utf-8")
        self.assertIn(f'("{old}", "prepare")', script)
        self.assertIn(f'("{old}", "finish")', script)

    def test_no_old_check_name_in_prose(self):
        old, _ = migration_types()
        old_text = old.replace("-", " ")
        history = f"### owner check (was `{old}`)"
        tracked = subprocess.run(["git", "ls-files", "-z"], cwd=SOURCE, capture_output=True, text=True,
                                 encoding="utf-8").stdout.split("\0")
        hits = []
        for name in tracked:
            if not name.endswith(".md") or name.startswith(("migrations/", "_echo/migrations/")):
                continue
            text = (SOURCE / name).read_text(encoding="utf-8", errors="ignore").lower()
            if name == "docs/design/release-flow.md":  # the one history line may name the old stage
                text = "\n".join(l for l in text.splitlines() if l.strip() != history)
            if old in text or old_text in text:
                hits.append(name)
        self.assertEqual(hits, [])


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

    def show(self, tid) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in ("ECHO_ROOT", "ECHO_TASK_SCOPE")}
        r = subprocess.run([sys.executable, "_echo/echo.py", "run", "tasks", "show", str(tid), "--json"], cwd=self.repo,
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

    def test_a_bad_fallback_is_refused_before_anything_is_made(self):
        self.refused(self.plan(tasks=[{"key": "a", "title": "A", "tier": "junior"},
                                      {"key": "b", "title": "B", "tier": "junior", "fallback": ["claude"]}]),
                     "fallback 'claude'", "agent:model")  # as written, not a derived dict

    def test_a_fallback_that_is_not_a_list_is_refused(self):
        self.refused(self.plan(tasks=[{"key": "a", "title": "A", "tier": "junior", "fallback": "claude:sonnet"}]),
                     "fallback", "list")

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

    def test_the_chain_end_is_senior_by_default(self):
        r = self.plan(tasks=[{"key": "a", "title": "A", "tier": "junior"}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        end = next(t for t in self.tasks() if t["type"] == "chain-end")
        self.assertEqual(end["fields"]["tier"], "senior")  # the one closing the chain, not a junior

    def test_the_chain_end_follows_every_owner_check_without_a_slow_tests_task(self):
        r = self.plan(tasks=[{"key": "a", "title": "A", "tier": "junior"}, {"key": "b", "title": "B", "tier": "middle"}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        made = self.tasks()
        self.assertNotIn("tests-slow", [t["type"] for t in made])
        end = next(t for t in made if t["type"] == "chain-end")
        checks = [t["id"] for t in made if t["type"] == "owner-check"]
        self.assertEqual(sorted(self.show(end["id"])["deps"]), sorted(checks))

    def test_the_plan_names_the_chain_ends_tier(self):
        r = self.plan(tier="middle", tasks=[{"key": "a", "title": "A", "tier": "junior"}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        end = next(t for t in self.tasks() if t["type"] == "chain-end")
        self.assertEqual(end["fields"]["tier"], "middle")

    def test_the_chain_end_is_never_below_the_highest_task(self):
        r = self.plan(tier="middle", tasks=[{"key": "a", "title": "A", "tier": "senior"}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        end = next(t for t in self.tasks() if t["type"] == "chain-end")
        self.assertEqual(end["fields"]["tier"], "senior")

    def test_a_bad_plan_tier_is_refused(self):
        self.refused(self.plan(tier="genius"), "genius")

    def test_a_bad_findings_setting_is_refused_before_anything_is_made(self):
        path = self.repo / "_echo/config.json"
        cfg = json.loads(path.read_text(encoding="utf-8"))
        cfg["mattflow"] = {"findings_agent": "claude"}
        path.write_text(json.dumps(cfg), encoding="utf-8")
        self.refused(self.plan(), "findings_agent", "alone")  # not later, as a blocked work task


class OwnerCheckTierTests(unittest.TestCase):
    def setUp(self):
        self.flow = load_flow()

    def test_the_hand_in_runs_fast_and_medium_within_ten_minutes_by_default(self):
        self.assertEqual(self.flow.BUDGET_END, 600)
        self.assertEqual(set(self.flow.END_NOT), {"slow", "very-slow"})

    def test_the_check_is_the_works_tier_but_at_least_middle(self):
        self.assertEqual([self.flow.check_tier(t) for t in ("junior", "middle", "senior")],
                         ["middle", "middle", "senior"])

    def test_the_owner_check_reads_the_unit(self):
        work = {"id": 1, "title": "W", "fields": {"chain": "chain/x", "slot": "s"},
                "sections": [{"name": "unit", "text": "ONE-UNIT-TEXT"}]}
        text = self.flow.check_input({"id": 2, "fields": {}}, work)
        self.assertIn("ONE-UNIT-TEXT", text)
        self.assertIn("one unit", text)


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


if __name__ == "__main__":
    unittest.main()
