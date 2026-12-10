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
        self.assertEqual(made["tasks"], {"api": {"work": 1, "tests": 2, "check": 3},
                                         "form": {"work": 4, "tests": 5, "check": 6}})
        self.assertEqual((made["chain"], made["slow"], made["end"]), ("chain/login", 7, 8))
        self.assertEqual([self.task(t)["deps"] for t in (2, 3, 4, 7, 8)], [[1], [2], [3], [3, 6], [7]])
        self.assertEqual(self.task(3)["fields"]["ttl"], "5m")
        self.run_echo("tasks", "release", "8")
        log = self.run_echo("runner", "start", "--once")

        statuses = {t: self.task(t)["status"] for t in range(1, 9)}
        self.assertEqual(statuses, dict.fromkeys(range(1, 9), "done"), log)
        calls = [json.loads(l) for l in self.agent_log.read_text(encoding="utf-8").splitlines()]
        # the tests (2, 5) and the slow tests (7) run no model
        self.assertEqual([(c["task"], c["resume"]) for c in calls],
                         [(1, False), (1, True), (3, False), (1, True), (3, False), (4, False), (4, True),
                          (6, False), (8, False)])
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

    def step(self, step: str, tid: int, fails: bool = False):
        """The type's prepare or finish of task `tid`, as the runner calls it; fails: its error text."""
        r = subprocess.run([sys.executable, "_echo/scripts/mattflow.py", step], input=json.dumps({"task": self.task(tid)}),
                           cwd=self.repo, capture_output=True, text=True, encoding="utf-8", env=self.env(), timeout=300)
        if fails:
            self.assertNotEqual(r.returncode, 0, r.stdout)
            return r.stderr
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout) if step == "prepare" else None

    def hand_in(self, tid: int) -> None:
        for status in ("work", "done"):
            self.run_echo("tasks", "move", str(tid), status)
        self.step("finish", tid)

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
        """A session of task `tid` running in the runner, or ended: through the runner's own tables code."""
        act = (f"db.add_run({tid}, backend='script')" if on else
               f"[db.end_run(r['id'], 'ended', 0) for r in db.open_runs() if r['task'] == {tid}]")
        code = ("import sys; from pathlib import Path; sys.path[:0] = ['_echo/scripts', '_echo']\n"
                "from tasks_lib.store import Store\nfrom runner_lib.db import RunnerDB\n"
                f"db = RunnerDB(Store(Path('.').resolve()))\n{act}\n")
        r = subprocess.run([sys.executable, "-c", code], cwd=self.repo, capture_output=True, text=True,
                           encoding="utf-8", env=self.env())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_sync_pulls_dev_into_the_chain_and_its_tasks_in_progress(self):
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "login", "tasks": [{"key": "api", "title": "Login API", "body": "x"}]}),
                        encoding="utf-8")
        self.run_echo("mattflow", "plan", str(plan))  # work 1, tests 2, check 3, slow 4, end 5
        self.run_echo("tasks", "release", "5")
        mine = Path(self.step("prepare", 1)["cwd"])  # task 1 in progress: its slot on task/1
        (mine / "shared.txt").write_text("task\n", encoding="utf-8")
        git(mine, "add", "shared.txt")
        git(mine, "commit", "-q", "-m", "work")
        self.push_to("chain/login", "_echo/note.txt", "the chain changes the installed copy\n")
        self.push_to("main", "shared.txt", "dev\n")  # dev moves on, against the task's change

        self.runner_running(1, True)  # a step of the chain still runs: the sync waits for it
        self.assertIn("suspended for sync #6", self.run_echo("tasks", "chain", "1", "sync"))
        self.assertEqual(self.task(1)["suspended"], [5])
        self.assertEqual(self.step("prepare", 6), {"wait": "chain #5: #1 still running its step"})
        self.runner_running(1, False)
        prep = self.step("prepare", 6)
        cwd = Path(prep["cwd"])
        self.assertIn("with dev (origin/main)", prep["input"])  # no dev setting: main
        self.assertIn(f"- chain/login in {cwd}", prep["input"])
        self.assertIn(f"- task/1 in {mine} (task #1, still in progress)", prep["input"])
        self.assertIn("the chain changes _echo/: `python _echo/echo.py bundle upgrade`", prep["input"])
        git(cwd, "merge", "-q", "--no-edit", "origin/main")
        self.hand_in(6)  # task/1 not merged yet: back to the agent
        sync = self.task(6)
        self.assertEqual(sync["status"], "repeat")
        self.assertIn("task/1", next(s["text"] for s in sync["sections"] if s["name"] == "sync"))
        self.assertEqual(self.task(1)["suspended"], [5])
        merge = subprocess.run(["git", "-C", str(mine), "merge", "-q", "--no-edit", "origin/main"], capture_output=True)
        self.assertNotEqual(merge.returncode, 0)  # a conflict in shared.txt
        self.hand_in(6)  # the merge half done: back again
        self.assertIn("the merge is not finished", next(s["text"] for s in self.task(6)["sections"]
                                                        if s["name"] == "sync"))
        (mine / "shared.txt").write_text("task\ndev\n", encoding="utf-8")  # the agent resolves it
        git(mine, "add", "shared.txt")
        git(mine, "commit", "-q", "--no-edit")
        self.hand_in(6)

        self.assertEqual(self.task(6)["status"], "done")
        self.assertNotIn("sync", [s["name"] for s in self.task(6)["sections"]])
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
        self.assertIn("Sync #6 merged dev (origin/main) into your branch task/1", note)

    def test_sync_without_a_free_slot_skips_and_reports_what_it_cannot_merge(self):
        cfg_path = self.repo / "_echo/config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["slots"], cfg["mattflow"]["dev"] = 1, "develop"
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        git(self.repo, "commit", "-q", "-am", "one slot, a dev branch")
        git(self.clone, "push", "-q", "origin", "origin/main:refs/heads/develop")
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "login", "tasks": [{"key": "a", "title": "A", "body": "x"},
                                                              {"key": "b", "title": "B", "body": "x"}]}),
                        encoding="utf-8")
        self.run_echo("mattflow", "plan", str(plan))  # work 1 and 4, slow 7, end 8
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
        self.assertIn("runner status unreadable", self.step("prepare", 9)["wait"])
        runner.with_suffix(".off").rename(runner)
        self.assertIn("chain/login has diverged from origin/chain/login", self.step("prepare", 9, fails=True))
        git(self.repo, "branch", "-f", "chain/login", "origin/chain/login")  # settled by hand
        prep = self.step("prepare", 9)
        cwd = Path(prep["cwd"])
        self.assertEqual(cwd.resolve(), (self.tmp / "repo.sync" / "9").resolve())  # all slots taken: a worktree beside the project
        self.assertIn("with dev (origin/develop)", prep["input"])
        self.assertNotIn("- task/1 in", prep["input"])
        self.assertIn("- task/1 (task #1): its folder", prep["input"])
        self.assertIn("- task/4 (task #4): no folder holds it", prep["input"])
        git(cwd, "merge", "-q", "--no-edit", "origin/develop")
        self.hand_in(9)

        self.assertEqual(self.task(9)["status"], "done")
        self.assertEqual(self.task(1)["suspended"], [])
        result = next(s["text"] for s in self.task(9)["sections"] if s["name"] == "result")
        self.assertIn("Not synced: task/1 (task #1)", result)
        self.assertIn("task/4 (task #4): no folder holds it", result)
        for tid in (1, 4):
            note = next(s["text"] for s in self.task(tid)["sections"] if s["name"] == "dev not merged")
            self.assertIn(f"Sync #9 did not merge dev (origin/develop) into your branch task/{tid}", note)
        self.assertFalse(cwd.exists())  # its worktree is gone
        self.assertTrue((mine / "left.txt").exists())  # the dirty folder was not touched
        pushed = subprocess.run(["git", "-C", str(self.origin), "ls-tree", "--name-only", "chain/login"],
                                capture_output=True, text=True).stdout.split()
        self.assertTrue({"dev.txt", "chain.txt"} <= set(pushed), pushed)

    def plan_one(self) -> None:
        """A chain of one task: work 1, tests 2, check 3, slow 4, end 5; a sync is 6."""
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "login", "tasks": [{"key": "api", "title": "Login API", "body": "x"}]}),
                        encoding="utf-8")
        self.run_echo("mattflow", "plan", str(plan))
        self.run_echo("tasks", "release", "5")

    def test_a_dropped_sync_leaves_no_folder_behind(self):
        cfg_path = self.repo / "_echo/config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["slots"] = 1
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        git(self.repo, "commit", "-q", "-am", "one slot")
        self.plan_one()
        self.step("prepare", 1)  # takes the one slot
        self.run_echo("tasks", "chain", "1", "sync")
        first = Path(self.step("prepare", 6)["cwd"])
        self.assertEqual(first.resolve(), (self.tmp / "repo.sync" / "6").resolve())
        self.run_echo("tasks", "move", "6", "dropped", "--reason", "given up")  # its folder still holds chain/login
        self.run_echo("tasks", "chain", "1", "resume")
        self.run_echo("tasks", "chain", "1", "sync")
        second = Path(self.step("prepare", 7)["cwd"])
        self.assertFalse(first.exists())  # freed before the next sync looked for the chain's folder
        self.assertEqual(second.resolve(), (self.tmp / "repo.sync" / "7").resolve())
        self.assertEqual((self.task(6)["fields"]["released"], self.task(7)["fields"]["own_worktree"]), (True, True))

    def test_sync_without_origin_merges_the_local_main(self):
        git(self.repo, "remote", "remove", "origin")
        self.plan_one()
        mine = Path(self.step("prepare", 1)["cwd"])
        (self.repo / "dev.txt").write_text("dev\n", encoding="utf-8")
        git(self.repo, "add", "dev.txt")
        git(self.repo, "commit", "-q", "-m", "dev")
        self.run_echo("tasks", "chain", "1", "sync")
        prep = self.step("prepare", 6)
        self.assertIn("with dev (main)", prep["input"])
        for folder in (Path(prep["cwd"]), mine):
            git(folder, "merge", "-q", "--no-edit", "main")
        self.hand_in(6)
        self.assertEqual((self.task(6)["status"], self.task(1)["suspended"]), ("done", []))
        files = subprocess.run(["git", "-C", str(self.repo), "ls-tree", "--name-only", "chain/login"],
                               capture_output=True, text=True).stdout.split()
        self.assertIn("dev.txt", files)


# Tests are lines `ID TAG ...` in *.fake files; ids in FAKE_FAIL always fail, the id in the file FAKE_FAIL_ONCE once;
# FAKE_SLEEP=id=N,... sleeps that long on them; each reports the seconds of SECONDS (its measured speed).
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
    once = Path(os.environ["FAKE_FAIL_ONCE"])
    if once.exists() and once.read_text().strip() in ids:
        fail.append(once.read_text().strip())
        once.unlink()
    report = {i: {"result": "failed" if i in fail else "passed", "seconds": SECONDS.get(i, 0.1)} for i in ids}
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


class MattFlowTestsTests(MattFlowTests):
    """The chain with the tests bundle: the tests run as tasks, never in the agents' sessions."""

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

    test_chain_from_plan_to_main = None  # covered without the tests bundle
    test_sync_pulls_dev_into_the_chain_and_its_tasks_in_progress = None
    test_sync_without_a_free_slot_skips_and_reports_what_it_cannot_merge = None
    test_a_dropped_sync_leaves_no_folder_behind = None
    test_sync_without_origin_merges_the_local_main = None

    def test_tests_run_as_tasks(self):
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "t", "tasks": [{"key": "a", "title": "Tested", "body": "x"}]}),
                        encoding="utf-8")
        made = json.loads(self.run_echo("mattflow", "plan", str(plan)))
        self.assertEqual((made["tasks"]["a"], made["slow"], made["end"]), ({"work": 1, "tests": 2, "check": 3}, 4, 5))
        self.run_echo("tasks", "release", "5")
        log = self.run_echo("runner", "start", "--once")

        self.assertEqual({t: self.task(t)["status"] for t in range(1, 6)}, dict.fromkeys(range(1, 6), "done"), log)
        calls = [json.loads(l) for l in self.agent_log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(c["task"], c["resume"]) for c in calls], [(1, False), (1, True), (3, False), (5, False)])
        self.assertIn("The tests of your task fail", calls[1]["prompt"])  # red: back to the same session
        self.assertIn("t1", calls[1]["prompt"])
        self.assertIn("slow tests", calls[3]["prompt"])  # the slow failure went to the chain's last agent
        self.assertIn("s1", calls[3]["prompt"])
        # the task's tests twice (red, green; its very-slow one too), the project's but slow once, the chain's slow
        self.assertEqual(self.run_log.read_text(encoding="utf-8").split("\n")[:-1], ["t1 v1", "t1 v1", "b1", "s1"])
        self.assertEqual(self.task(2)["fields"]["rounds"], 1)
        self.assertNotIn("tests", [s["name"] for s in self.task(1)["sections"]])
        gh = [json.loads(l) for l in self.gh_log.read_text(encoding="utf-8").splitlines()]
        creates = [(a[a.index("--head") + 1], a[a.index("--base") + 1]) for a in gh if a[:2] == ["pr", "create"]]
        self.assertEqual(creates, [("task/1", "chain/t"), ("chain/t", "main")])
        self.assertEqual(json.loads(self.run_echo("problems", "list", "--json")), [])

    def test_sync_red_goes_back_to_its_agent_and_a_chain_suspended_by_hand_stays_suspended(self):
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "t", "tasks": [{"key": "a", "title": "Tested", "body": "x"}]}),
                        encoding="utf-8")
        self.run_echo("mattflow", "plan", str(plan))
        self.run_echo("tasks", "release", "5")
        self.run_echo("tasks", "chain", "5", "suspend")  # by hand, before the sync
        self.step("prepare", 1)  # task/1 and chain/t exist
        self.push_to("chain/t", "t.fake", "t1\n")  # the chain's test; it fails once (FAKE_FAIL_ONCE)
        self.push_to("main", "dev.txt", "dev\n")
        self.assertIn("stays suspended after it", self.run_echo("tasks", "chain", "5", "sync"))
        cwd = Path(self.step("prepare", 6)["cwd"])
        mine = Path(self.task(1)["fields"]["slot"])
        for folder in (cwd, mine):
            git(folder, "merge", "-q", "--no-edit", "origin/main")
        self.hand_in(6)
        sync = self.task(6)
        self.assertEqual(sync["status"], "repeat")  # red: back to the sync's agent
        self.assertIn("t1", next(s["text"] for s in sync["sections"] if s["name"] == "tests"))
        self.assertEqual(self.task(1)["sync"], {"5": 6})
        self.hand_in(6)
        self.assertEqual(self.task(6)["status"], "done")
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
        cwd = Path(self.step("prepare", 6)["cwd"])
        self.assertEqual(self.task(6)["fields"]["sync_branches"][0]["red_before"], ["fake:w1"])
        for folder in (cwd, mine):
            git(folder, "merge", "-q", "--no-edit", "origin/main")
        self.extra_env = {"FAKE_FAIL": "s1,w1,w2"}  # the merge broke w2
        self.hand_in(6)
        self.assertEqual(self.task(6)["status"], "repeat")
        back = next(s["text"] for s in self.task(6)["sections"] if s["name"] == "tests")
        self.assertIn("fake:w2", back)
        self.assertIn("failing before the merge too, that task's unfinished work, not yours: fake:w1", back)
        self.extra_env = {"FAKE_FAIL": "s1,w1"}  # the sync's agent fixed w2; w1 is still the task's
        self.hand_in(6)
        self.assertEqual((self.task(6)["status"], self.task(1)["suspended"]), ("done", []))
        result = next(s["text"] for s in self.task(6)["sections"] if s["name"] == "result")
        self.assertIn("Red before the sync and still red, left to their tasks: task/1: fake:w1", result)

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
        self.extra_env = {"FAKE_SLEEP": "z1=30", "FAKE_FAIL": ""}
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "t", "tasks": [{"key": "a", "title": "Tested", "body": "x"}]}),
                        encoding="utf-8")
        self.run_echo("mattflow", "plan", str(plan))
        self.run_echo("tasks", "release", "5")
        log = self.run_echo("runner", "start", "--once")

        self.assertEqual({t: self.task(t)["status"] for t in range(1, 6)}, dict.fromkeys(range(1, 6), "done"), log)
        calls = [json.loads(l) for l in self.agent_log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(c["task"], c["resume"]) for c in calls], [(1, False), (1, True), (3, False), (5, False)])
        self.assertIn("took over 4s and were killed; that is not your fault", calls[1]["prompt"])
        self.assertEqual(self.task(1)["fields"]["tests_pick"], ["fake:b1"])
        self.assertNotIn("pick tests", [s["name"] for s in self.task(1)["sections"]])
        # the task's tests; the project's (killed in z1); the picked one; the chain's slow ones
        self.assertEqual(self.run_log.read_text(encoding="utf-8").split("\n")[:-1], ["t1 v1", "b1 z1", "b1", "s1"])


class MattFlowPlanTests(unittest.TestCase):
    """`mattflow plan` alone: the tasks it makes, nothing runs (no origin, no runner); one install for the class."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        cls.repo = Path(tmp.name).resolve()
        git(cls.repo, "init", "-q", "-b", "main")
        install(SOURCE, cls.repo, ["matt-flow"])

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
        plan = {"name": "p", "priority": 2, "tasks": [{"key": "a", "title": "A", "body": "x", "priority": 5}]}
        (self.repo / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        made = json.loads(self.run_echo("mattflow", "plan", "plan.json").stdout)
        prio = {t["id"]: t["priority"] for t in json.loads(self.run_echo("tasks", "list", "--json").stdout)}
        self.assertEqual(prio, {1: 5, 2: 5, 3: 5, made["slow"]: 5, made["end"]: 5})  # the chain's last two: the highest

    def priorities(self, plan: dict) -> dict:
        """title -> the priority field the plan gives it (None: no field), without making any task."""
        code, err, calls = self.plan_calls(plan)
        self.assertEqual(code, 0, err)
        out = {}
        for c in calls:
            if c[0] == "add":
                fields = [c[i + 1] for i, x in enumerate(c) if x == "--field"]
                out[c[1]] = next((int(f.split("=")[1]) for f in fields if f.startswith("priority=")), None)
        return out

    def test_plan_priority_of_a_task_falls_back_to_the_plans(self):
        got = self.priorities({"name": "p", "priority": 2, "tasks": [
            {"key": "a", "title": "A", "priority": 5}, {"key": "b", "title": "B", "after": ["a"]},
            {"key": "c", "title": "C", "priority": 0, "after": ["a"]}]})
        self.assertEqual({t: got[t] for t in ("A", "Tests: A", "Human check: A")}, dict.fromkeys(
            ("A", "Tests: A", "Human check: A"), 5))
        self.assertEqual({got[t] for t in ("B", "Tests: B", "Human check: B")}, {2})
        self.assertEqual({got[t] for t in ("C", "Tests: C", "Human check: C")}, {None})  # its own 0 beats the plan's 2
        self.assertEqual((got["Slow tests: p"], got["Finish: p"]), (5, 5))  # the highest of the plan and its tasks

    def test_the_chains_last_tasks_get_the_highest_priority_even_with_only_per_task_ones(self):
        got = self.priorities({"name": "p", "tasks": [
            {"key": "a", "title": "A", "priority": 5}, {"key": "b", "title": "B", "priority": 3, "after": ["a"]}]})
        self.assertEqual((got["Slow tests: p"], got["Finish: p"]), (5, 5))
        got = self.priorities({"name": "p", "tasks": [{"key": "a", "title": "A", "priority": -4}]})
        self.assertEqual((got["Slow tests: p"], got["Finish: p"]), (-4, -4))
        got = self.priorities({"name": "p", "priority": 2, "tasks": [{"key": "a", "title": "A", "priority": 1}]})
        self.assertEqual((got["Slow tests: p"], got["Finish: p"]), (2, 2))  # the plan's own is the highest here
        got = self.priorities({"name": "p", "tasks": [{"key": "a", "title": "A"}]})
        self.assertEqual((got["Slow tests: p"], got["Finish: p"]), (None, None))  # no priority anywhere: none written

    def test_plan_priority_is_checked_before_any_task_is_made(self):
        for bad in ("high", 11, True):
            code, err, calls = self.plan_calls({"name": "q", "tasks": [{"key": "a", "title": "A", "priority": bad}]})
            self.assertEqual(code, 1)
            self.assertIn("priority must be an integer from -10 to 10", err)
            self.assertEqual(calls, [])  # refused before any task is made


if __name__ == "__main__":
    unittest.main()
