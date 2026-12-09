import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from echo_lib.install import install
from tests.helpers import git

SOURCE = Path(__file__).resolve().parent.parent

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
        if t["title"] == "Login API":
            tasks("finding", tid, "the session cache is global")
        if t["title"] == "Login form":
            open("left.txt", "w", encoding="utf-8").write("not committed\\n")
    elif "uncommitted changes" in prompt:
        subprocess.run(["git", "add", "left.txt"], check=True)
        subprocess.run(["git", "commit", "-q", "-m", "left.txt"], check=True)
    elif "test wishes" in prompt:
        commit("test_task" + tid + ".txt", "test")
    else:
        commit("task" + tid + ".txt", "changed after the notes")
    tasks("section", tid, "result", "made " + t["title"])
elif t["type"] == "human-check":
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
            "runner": {"agent": "script", "model": str(self.tmp / "agent.py"), "poll_seconds": 0.2},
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
        for k in ("ECHO_ROOT", "ECHO_TASK_SCOPE"):
            e.pop(k, None)
        return e

    def run_echo(self, *args) -> str:
        r = subprocess.run([sys.executable, "_echo/echo.py", "run", *args], cwd=self.repo, capture_output=True,
                           text=True, encoding="utf-8", env=self.env(), timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def task(self, tid: int) -> dict:
        return json.loads(self.run_echo("tasks", "show", str(tid), "--json"))

    def test_chain_from_plan_to_main(self):
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "login", "title": "Login", "tasks": [
            {"key": "form", "title": "Login form", "body": "A form that posts.", "after": ["api"]},
            {"key": "api", "title": "Login API", "body": "POST /login.", "test_wishes": "An empty password."},
        ]}), encoding="utf-8")
        made = json.loads(self.run_echo("mattflow", "plan", str(plan)))
        self.assertEqual(made["tasks"], {"api": {"work": 1, "check": 2}, "form": {"work": 3, "check": 4}})
        self.assertEqual((made["chain"], made["end"]), ("chain/login", 5))
        self.assertEqual(self.task(3)["deps"], [2])
        self.assertEqual(self.task(5)["deps"], [2, 4])
        self.run_echo("tasks", "release", "5")
        log = self.run_echo("runner", "start", "--once")

        statuses = {t: self.task(t)["status"] for t in range(1, 6)}
        self.assertEqual(statuses, dict.fromkeys(range(1, 6), "done"), log)
        calls = [json.loads(l) for l in self.agent_log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(c["task"], c["resume"]) for c in calls],
                         [(1, False), (1, True), (2, False), (1, True), (2, False), (3, False), (3, True),
                          (4, False), (5, False)])
        w1 = [c for c in calls if c["task"] == 1]
        self.assertIn("An empty password.", w1[1]["prompt"])
        self.assertIn("I'd rather name the handler login.", w1[2]["prompt"])
        self.assertEqual(len({c["cwd"] for c in w1}), 1)  # the same slot all along
        self.assertIn("the session cache is global", calls[5]["prompt"])
        self.assertIn(".gitignore", calls[6]["prompt"])  # the uncommitted file went back to the agent
        self.assertNotIn("commit", [s["name"] for s in self.task(3)["sections"]])  # and the note went once it passed
        for c in calls:
            if c["type"] == "work":
                for word in ("critic", "review", "acceptance"):
                    self.assertNotIn(word, c["prompt"].lower())

        gh = [json.loads(l) for l in self.gh_log.read_text(encoding="utf-8").splitlines()]
        creates = [(a[a.index("--head") + 1], a[a.index("--base") + 1]) for a in gh if a[:2] == ["pr", "create"]]
        self.assertEqual(creates, [("task/1", "chain/login"), ("task/3", "chain/login"), ("chain/login", "main")])
        self.assertEqual(len([a for a in gh if a[:2] == ["pr", "merge"]]), 2)
        tokens = Path(str(self.gh_log) + ".tokens").read_text(encoding="utf-8").splitlines()
        self.assertEqual(set(map(json.loads, tokens)), {"tok-owner"})  # pr view, create, merge: as the project's account
        files = subprocess.run(["git", "-C", str(self.origin), "ls-tree", "--name-only", "chain/login"],
                               capture_output=True, text=True).stdout.split()
        self.assertTrue({"task1.txt", "test_task1.txt", "task3.txt"} <= set(files))
        self.assertEqual(self.task(2)["fields"]["rounds"], 2)
        self.assertEqual(self.task(1)["fields"]["merged"], True)


if __name__ == "__main__":
    unittest.main()
