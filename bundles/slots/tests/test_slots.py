"""slots: reserve and borrow by tag, pr:start and pr:after, the commit guard, the slots points, the guard's lock, a
refused preparation's record and pause."""
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from echo.testkit import TestCase, module

FAKE_GH = """import json, os, sys
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if os.environ.get("FAKE_GH_FAIL"):
    print("gh: no permission", file=sys.stderr); sys.exit(1)
if sys.argv[1:3] == ["pr", "view"]:
    print("no pull requests found", file=sys.stderr); sys.exit(1)
print("https://example.test/pr/1")
"""

HOOK = {"name": "hook", "description": "the project's slot steps.", "api": 1, "requires": {"slots": ">=1"},
        "commands": {"after": "hook:after"},
        "contrib": {"slots:created": [{"id": "created", "run": "hook:created"}],
                    "slots:reserved": [{"id": "reserved", "run": "hook:reserved"}],
                    "slots:released": [{"id": "released", "run": "hook:released"}],
                    "slots:note": [{"id": "note", "run": "hook:note"}]}}
HOOK_PY = """import json, os, subprocess, time
from pathlib import Path
from echo_ext.slots import state


def _log(api, point, p):
    if os.environ.get("SLOT_LOG"):
        with open(os.environ["SLOT_LOG"], "a", encoding="utf-8") as f:
            f.write(json.dumps({"point": point, **p, "expect": os.environ.get(state.EXPECT_ENV)}) + "\\n")
    if os.environ.get("SLOT_FAIL") == point:
        raise api.Refuse("failed on purpose")


def created(api, p):
    if os.environ.get("SLOT_HEAD"):  # where the slot stands while it is prepared
        def git(*a):
            return subprocess.run(["git", "-C", p["path"], *a], capture_output=True, text=True).stdout.strip()
        p = {**p, "head": git("symbolic-ref", "-q", "--short", "HEAD") or git("rev-parse", "HEAD")}
    if os.environ.get("SLOT_SLOW"):  # a slow preparation: other reservers come while it runs
        time.sleep(float(os.environ["SLOT_SLOW"]))
    _log(api, "created", p)


def reserved(api, p):
    _log(api, "reserved", p)
    if os.environ.get("SLOT_WRITE"):  # a write into the slot under its guard, bound to this reservation
        with state.write_guard(api, Path(p["path"]), p["reservation"]) as s:
            (Path(p["path"]) / "written.txt").write_text(str(s.number), encoding="utf-8")


def released(api, p):
    _log(api, "released", p)


def note(api, p):
    return os.environ.get("SLOT_NOTE") or None


def after(api, argv):
    api.of("slots").point("pr:after").call({"branch": argv[0], "base": "main", "url": "u"})
    return 0
"""


def out(where: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True, check=True).stdout.strip()


class SlotsTest(TestCase):
    def setUp(self):
        self.tmp = self.temp_root()
        hook = self.tmp / "hook"
        (hook / "src").mkdir(parents=True)
        (hook / "unit.json").write_text(json.dumps(HOOK), encoding="utf-8")
        (hook / "src" / "hook.py").write_text(HOOK_PY, encoding="utf-8")
        (self.tmp / "fake_gh.py").write_text(FAKE_GH, encoding="utf-8")
        self.gh_log = self.tmp / "gh.log"
        self.slot_log = self.tmp / "slot.log"

    def proj(self, slots=None, pr=None, origin=True, units=("slots",)):
        configure = {"slots": {"count": 2, **(slots or {})}}
        if pr:
            configure["pr"] = pr
        p = self.project(units=list(units), extra=[self.tmp / "hook"],
                         local={"requires": {"slots": ">=1", "pr": ">=1"}, "configure": configure})
        if origin:
            self.origin = p.tmp / "origin.git"
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
            p.git("remote", "add", "origin", str(self.origin))
            p.git("push", "-q", "-u", "origin", "main")
            p.git("remote", "set-head", "origin", "main")
        self.slots = p.tmp / "project.slots"
        return p

    def env(self, **extra) -> dict:
        return {"ECHO_GH": str(self.tmp / "fake_gh.py"), "FAKE_GH_LOG": str(self.gh_log),
                "SLOT_LOG": str(self.slot_log), **extra}

    def slots_cmd(self, p, *argv, cwd=None, **env):
        return p.run("slots", *argv, cwd=cwd, env=self.env(**env))

    def pr_cmd(self, p, *argv, cwd=None, **env):
        return p.run("pr", *argv, cwd=cwd, env=self.env(**env))

    def commit(self, where: Path, name: str) -> None:
        (where / name).write_text("work\n", encoding="utf-8")
        out(where, "add", name)
        out(where, "commit", "-q", "-m", name)

    def log(self) -> list[dict]:
        return [json.loads(x) for x in self.slot_log.read_text(encoding="utf-8").splitlines()] \
            if self.slot_log.exists() else []

    def holder(self, p, n: int) -> Path:
        return Path(p.git("rev-parse", "--path-format=absolute", "--git-common-dir")) / f"echo/data/slots/slots/{n}.json"

    def refusals(self, p, n: int) -> Path:
        return self.holder(p, n).with_name(f"{n}.refused.json")

    def refusal(self, p, n: int) -> dict:
        return json.loads(self.refusals(p, n).read_text(encoding="utf-8"))

    def pause_over(self, p, n: int) -> None:
        """The slot's pause, over: its record's next try moved to the past (a fixture's clock)."""
        r = self.refusal(p, n)
        r["next"] = (datetime.fromisoformat(r["next"]) - timedelta(hours=2)).isoformat()
        self.refusals(p, n).write_text(json.dumps(r), encoding="utf-8")

    def created_count(self) -> int:
        return sum(e["point"] == "created" for e in self.log())

    def started(self, p, *argv, **env) -> subprocess.Popen:
        """A slots command running beside the test."""
        return subprocess.Popen([sys.executable, str(p.root / "_echo" / "client" / "echo.py"), "slots", *argv],
                                cwd=p.root, env=p.env(**self.env(**env)), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8")

    def wait_for_preparation(self, p, run: subprocess.Popen) -> None:
        """Until RUN's preparation of slot 1 has begun: its attempt is recorded as one that did not finish."""
        def began():
            return self.refusals(p, 1).exists() and "did not finish" in self.refusal(p, 1)["reason"]
        start = time.monotonic()
        while not began() and run.poll() is None and time.monotonic() - start < 60:
            time.sleep(0.05)
        self.assertTrue(began(), "the preparation never began")

    def old_hook_proj(self):
        """Base branch tracks echo's old generated .codex/hooks.json (an old sync writes it); `new` is the new
        branch: `agents` sync writes the hook locally and `.codex/.gitignore` ignores it."""
        p = self.proj(slots={"count": 1}, units=("slots", "agents"))
        local = p.root / "_echo" / "local"
        original = (local / "unit.json").read_text(encoding="utf-8")
        data = json.loads(original)
        data.setdefault("requires", {})["agents"] = ">=1"
        data["disable"] = ["agents:agent-files"]
        data["contrib"] = {"core:sync": [{"id": "old-hook", "run": "old:sync"}]}
        (local / "unit.json").write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="\n")
        (local / "src").mkdir(exist_ok=True)
        old_group = [{"matcher": "startup|resume|clear|compact",
                      "hooks": [{"type": "command", "command": 'old-python -c "old"'}]}]
        (local / "src" / "old.py").write_text(
            "from echo_ext.agents.session import LINE\n\n"
            "GROUP = " + repr(old_group) + "\n\n"
            "def sync(api, payload):\n"
            "    return {'fragments':\n"
            "            [{'path': f, 'marker': 'agents', 'text': LINE} for f in ('CLAUDE.md', 'AGENTS.md')] +\n"
            "            [{'path': f, 'json': ['hooks', 'SessionStart'], 'value': GROUP}\n"
            "             for f in ('.claude/settings.local.json', '.codex/hooks.json')]}\n",
            encoding="utf-8", newline="\n")
        codex = p.root / ".codex"
        codex.mkdir(exist_ok=True)
        (codex / "hooks.json").write_text(
            json.dumps({"hooks": {"SessionStart": old_group}}, indent=2) + "\n", encoding="utf-8", newline="\n")
        out(p.root, "add", "-A")
        out(p.root, "commit", "-q", "-m", "base branch tracks the old generated hook")
        out(p.root, "push", "-q", "origin", "main")
        out(p.root, "checkout", "-q", "-b", "new")
        (local / "unit.json").write_text(original, encoding="utf-8", newline="\n")
        (local / "src" / "old.py").unlink()
        out(p.root, "rm", "-q", ".codex/hooks.json")
        codex.mkdir(exist_ok=True)
        (codex / ".gitignore").write_text("/hooks.json\n", encoding="utf-8", newline="\n")
        out(p.root, "add", "-A")
        out(p.root, "commit", "-q", "-m", "echo's generated codex hook is local")
        out(p.root, "push", "-q", "origin", "new")
        out(p.root, "checkout", "-q", "main")
        return p, old_group

    def lock(self, p, n: int):
        state = module("slots.state")
        return state.slot(p.api("slots"), n).locked()

    def test_a_slot_carries_many_tags_and_serves_each(self):
        p = self.proj(slots={"tags": {"ARC": "all", "Work": [1]}})
        self.assertEqual(self.slots_cmd(p, "init").returncode, 0)
        self.assertEqual(self.slots_cmd(p, "reserve", "t1").returncode, 0)
        r = self.slots_cmd(p, "reserve", "t2")
        self.assertEqual(r.returncode, 1)
        self.assertIn("all slots are taken, the task cannot start now (1: t1)", r.stderr)
        r = self.slots_cmd(p, "reserve", "arc-1", "--detach", "HEAD", "--tag", "ARC")
        self.assertIn("reserved slot 2 for arc-1", r.stdout, r.stderr)
        self.assertIn("slot 2 [ARC]: reserved: arc-1", self.slots_cmd(p, "status").stdout)
        r = self.slots_cmd(p, "reserve", "arc-2", "--detach", "HEAD", "--tag", "ARC")
        self.assertIn("all slots of the tag ARC are taken, the task cannot start now (1: t1, 2: arc-1)", r.stderr)
        self.assertEqual(self.slots_cmd(p, "release", "--slot", "1", "--force").returncode, 0)
        r = self.slots_cmd(p, "reserve", "arc-2", "--detach", "HEAD", ECHO_SLOT_TAG="ARC")
        self.assertIn("reserved slot 1 for arc-2", r.stdout)  # shared with the tasks: ARC took it first
        self.assertIn("slot 1 [ARC Work]: reserved: arc-2", self.slots_cmd(p, "status").stdout)
        self.assertIn("all slots are taken, the task cannot start now (1: arc-2)",
                      self.slots_cmd(p, "reserve", "t2").stderr)
        self.assertIn("no slot has the tag Other",
                      self.slots_cmd(p, "reserve", "x", "--detach", "HEAD", ECHO_SLOT_TAG="Other").stderr)

    def test_bad_tags_are_refused(self):
        r = self.slots_cmd(self.proj(slots={"tags": {"ARC": [3]}}, origin=False), "status")
        self.assertEqual(r.returncode, 1)
        self.assertIn("slots setting tags: ARC names slots [3], there are 2", r.stderr)
        r = self.slots_cmd(self.proj(slots={"tags": {"TestsOnly": 2}}, origin=False), "status")
        self.assertEqual(r.returncode, 1)
        self.assertIn("settings of slots", r.stderr)

    def test_full_cycle(self):
        p = self.proj()
        r = self.pr_cmd(p, "start", "t1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("reserved slot 1 for t1: branch task/t1 from origin/main", r.stdout)
        slot1 = self.slots / "1"
        self.assertEqual(out(slot1, "branch", "--show-current"), "task/t1")
        self.assertTrue((slot1 / ".claude" / "settings.local.json").is_file())  # its agent files: sync ran in it
        self.assertEqual(self.slots_cmd(p, "reserve", "t2").returncode, 0)
        r = self.slots_cmd(p, "reserve", "t3")
        self.assertEqual(r.returncode, 1)
        self.assertIn("all slots are taken, the task cannot start now (1: t1, 2: t2)", r.stderr)
        self.assertIn("slot 1: reserved: t1 on task/t1", self.slots_cmd(p, "status").stdout)

        self.commit(slot1, "feature.txt")
        r = self.pr_cmd(p, "open", "--title", "Feature", "--body", "Adds it.", cwd=slot1)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("https://example.test/pr/1", r.stdout)
        self.assertIn("refs/heads/task/t1", out(self.origin, "ls-remote", "--heads", "."))
        self.assertEqual(out(slot1, "branch", "--list", "task/t1"), "")  # the PR freed the slot, branch deleted
        self.assertEqual(out(slot1, "branch", "--show-current"), "")
        self.assertIn("slot 1: free", self.slots_cmd(p, "status").stdout)
        r = self.slots_cmd(p, "reserve", "t3")
        self.assertIn("reserved slot 1 for t3", r.stdout)
        self.assertEqual(out(slot1, "log", "-1", "--format=%s"), "init")  # a fresh branch from main

    def test_base_branch_keep_slot_and_continue(self):
        p = self.proj()
        p.git("push", "-q", "origin", "main:refs/heads/chain/x")
        r = self.pr_cmd(p, "start", "t1", "--base", "chain/x")
        self.assertIn("branch task/t1 from origin/chain/x", r.stdout, r.stderr)
        slot1 = self.slots / "1"
        self.commit(slot1, "a.txt")
        r = self.pr_cmd(p, "open", "--title", "A", cwd=slot1, ECHO_PR_KEEP_SLOT="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        create = [json.loads(x) for x in self.gh_log.read_text(encoding="utf-8").splitlines()][-1]
        self.assertEqual(create[2:4], ["--base", "chain/x"])  # the base `start` remembered
        self.assertIn("slot 1: reserved: t1 on task/t1", self.slots_cmd(p, "status").stdout)  # kept
        self.slots_cmd(p, "release", "--force", cwd=slot1)
        r = self.slots_cmd(p, "reserve", "t1", "--base", "chain/x")
        self.assertIn("branch task/t1 continued from origin/task/t1", r.stdout, r.stderr)
        self.assertEqual(out(slot1, "log", "-1", "--format=%s"), "a.txt")

    def test_reserve_starts_from_the_dev_branch(self):
        p = self.proj(pr={"dev": "develop"})
        p.git("push", "-q", "origin", "main:refs/heads/develop")
        r = self.pr_cmd(p, "start", "t1")
        self.assertIn("reserved slot 1 for t1: branch task/t1 from origin/develop", r.stdout, r.stderr)
        self.assertEqual(self.slots_cmd(p, "release", "--force", "--slot", "1").returncode, 0)
        r = self.pr_cmd(p, "start", "t2", "--base", "main")  # an explicit base never reads the dev branch
        self.assertIn("branch task/t2 from origin/main", r.stdout, r.stderr)

    def test_missing_dev_branch_stops_the_start(self):
        p = self.proj(pr={"dev": "develop"})
        r = self.pr_cmd(p, "start", "t1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the dev branch 'develop' (pr setting dev) is not on origin", r.stderr)
        self.assertIn("slot 1: free", self.slots_cmd(p, "status").stdout)

    def test_without_origin_a_local_branch_is_continued(self):
        p = self.proj(origin=False)
        p.git("branch", "chain/x")
        p.git("commit", "-q", "--allow-empty", "-m", "main moves on")
        r = self.slots_cmd(p, "reserve", "t1", "--branch", "chain/x")
        self.assertIn("reserved slot 1 for t1: branch chain/x continued", r.stdout, r.stderr)
        self.assertEqual(out(self.slots / "1", "log", "-1", "--format=%s"), "init")  # its own commit, not main's

    def pre_commit(self, p, where: Path):
        return p.run("git-hook", "pre-commit", cwd=where, env=self.env())

    def test_commit_guard_and_release(self):
        p = self.proj()
        self.slots_cmd(p, "reserve", "t1")
        slot1 = self.slots / "1"
        self.assertEqual(self.pre_commit(p, slot1).returncode, 0, self.pre_commit(p, slot1).stderr)
        self.assertEqual(self.pre_commit(p, p.root).returncode, 0)  # outside slots commits pass
        self.assertIn("released slot 1; branch task/t1 kept", self.slots_cmd(p, "release", cwd=slot1).stdout)
        r = self.pre_commit(p, slot1)
        self.assertEqual(r.returncode, 2)
        self.assertIn("slots:guard: slot 1 is not reserved", r.stderr)

        self.assertIn("reserved slot 1", self.slots_cmd(p, "reserve", "t4").stdout)
        out(slot1, "switch", "-q", "-c", "elsewhere")
        self.assertIn("slot 1 is reserved for task/t4, but the commit is on elsewhere", self.pre_commit(p, slot1).stderr)
        out(slot1, "switch", "-q", "task/t4")

        self.commit(slot1, "z.txt")
        (slot1 / "dirty.txt").write_text("x\n", encoding="utf-8")
        self.assertIn("--force", self.slots_cmd(p, "release", cwd=slot1).stderr)
        r = self.pr_cmd(p, "open", "--title", "T", cwd=slot1, FAKE_GH_FAIL="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("gh: no permission", r.stderr)
        self.assertIn("slot 1: reserved", self.slots_cmd(p, "status").stdout)
        r = self.pr_cmd(p, "open", "--title", "T", cwd=slot1)  # untracked work: the PR opens, the slot is kept
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("slot 1 kept: slot 1 has uncommitted changes", r.stderr)
        self.assertEqual(self.slots_cmd(p, "release", "--force", cwd=slot1).returncode, 0)
        self.assertFalse((slot1 / "dirty.txt").exists())

    def test_release_with_expectations_leaves_another_tasks_reservation(self):
        p = self.proj()
        self.assertEqual(self.slots_cmd(p, "reserve", "t1").returncode, 0)
        slot1 = self.slots / "1"
        (slot1 / "dirty.txt").write_text("keep\n", encoding="utf-8")
        r = self.slots_cmd(p, "release", "--force", "--expect-task", "t2", "--expect-branch", "task/t2", cwd=slot1)
        self.assertEqual(r.returncode, 3)
        self.assertIn("reserved for t1 on task/t1", r.stdout)
        self.assertTrue((slot1 / "dirty.txt").exists())
        r = self.slots_cmd(p, "release", "--force", "--expect-task", "t1", "--expect-branch", "task/t1", cwd=slot1)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((slot1 / "dirty.txt").exists())
        r = self.slots_cmd(p, "release", "--force", "--slot", "1", "--expect-task", "t1", "--expect-branch", "task/t1")
        self.assertEqual(r.returncode, 3)
        self.assertIn("slot 1 is free", r.stdout)

    def test_the_count_defaults_to_three(self):
        p = self.project(units=["slots"], local={"requires": {"slots": ">=1"}})
        lines = p.run("slots", "status").stdout.splitlines()
        self.assertEqual([x[:6] for x in lines], ["slot 1", "slot 2", "slot 3"])

    def test_slot_points(self):
        p = self.proj()
        r = self.pr_cmd(p, "start", "t1")
        self.assertEqual(r.returncode, 0, r.stderr)
        slot1 = self.slots / "1"
        created, reserved = self.log()
        # The hook gets the real paths: the temporary folder may be named by its Windows short name (A~1).
        self.assertEqual(created, {"point": "created", "slot": 1, "path": str(slot1.resolve()),
                                   "main": str(p.root.resolve()),
                                   "expect": None})
        self.assertEqual((reserved["point"], reserved["task"], reserved["branch"]), ("reserved", "t1", "task/t1"))
        self.assertEqual(reserved["expect"], reserved["reservation"])
        self.assertEqual(reserved["reservation"], json.loads(self.holder(p, 1).read_text(encoding="utf-8"))["id"])
        self.assertEqual(self.slots_cmd(p, "release", cwd=slot1).returncode, 0)
        self.assertEqual(self.log()[-1]["point"], "released")

        self.slots_cmd(p, "reserve", "t2")  # slot 1 is prepared already: no second created
        self.assertEqual([e["point"] for e in self.log()[3:]], ["reserved"])
        self.assertIn("slot 1: reserved: t2 on task/t2 since", self.slots_cmd(p, "status").stdout)
        self.assertIn(", held by chain #7", self.slots_cmd(p, "status", SLOT_NOTE="held by chain #7").stdout)
        self.slots_cmd(p, "release", "--slot", "1")

        r = self.slots_cmd(p, "reserve", "t3", SLOT_FAIL="reserved")
        self.assertEqual(r.returncode, 1)
        self.assertIn("slot 1 not reserved, slots:reserved refused:\nhook:reserved: failed on purpose", r.stderr)
        self.assertIn("slot 1: free", self.slots_cmd(p, "status").stdout)
        self.assertEqual(out(slot1, "branch", "--list", "task/t3"), "")

        self.slots_cmd(p, "reserve", "t4")
        r = self.slots_cmd(p, "release", cwd=slot1, SLOT_FAIL="released")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("warning: slots:released refused (the slot is free)", r.stderr)
        self.assertIn("slot 1: free", self.slots_cmd(p, "status").stdout)

    def test_failed_preparation_keeps_the_slot(self):
        p = self.proj()
        r = self.slots_cmd(p, "reserve", "t1", SLOT_FAIL="created")
        self.assertEqual(r.returncode, 1)
        first = r.stderr.splitlines()[0]
        self.assertTrue(first.startswith("echo: no slot is free now, the task waits: slot 1 is not prepared "
                                         "(hook:created: failed on purpose; 1 attempt, the last at "), first)
        self.assertIn("; slot 2 is not prepared (hook:created: failed on purpose; 1 attempt", first)
        self.assertEqual(module("slots.slots").wait_reason(r.stderr), first[len("echo: "):])  # the runner's reason
        self.assertTrue((self.slots / "1").is_dir())  # never deleted
        self.assertIn("slot 1: free, not prepared (hook:created: failed on purpose; 1 attempt, the last at ",
                      self.slots_cmd(p, "status").stdout)
        self.assertEqual(self.slots_cmd(p, "init", SLOT_FAIL="created").returncode, 1)  # by hand: at once
        self.assertEqual(self.refusal(p, 1)["attempts"], 2)
        r = self.slots_cmd(p, "prepare", "--slot", "2")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "slot 2: prepared"), r.stderr)
        self.assertFalse(self.refusals(p, 2).exists())  # a success clears the record
        self.assertIn("reserved slot 2 for t1", self.slots_cmd(p, "reserve", "t1").stdout)  # 1 waits out its pause
        self.assertIn("slot 1: free, not prepared (hook:created: failed on purpose; 2 attempts",
                      self.slots_cmd(p, "status").stdout)
        r = self.slots_cmd(p, "reserve", "t2")
        self.assertIn("no slot is free now, the task waits: slot 1 is not prepared", r.stderr)
        self.assertIn("; slot 2 is taken by t1", r.stderr)
        self.assertIn("slot 1: prepared\nslot 2: reserved, skipped", self.slots_cmd(p, "prepare").stdout)
        self.assertFalse(self.refusals(p, 1).exists())
        self.assertIn("slot 1: free  ", self.slots_cmd(p, "status").stdout)

    def test_a_refused_preparation_is_tried_again_once_per_pause(self):
        """5 min after the first refusal, doubling: every reserve before that leaves the slot without asking again."""
        p = self.proj(slots={"count": 1})
        self.assertEqual(self.slots_cmd(p, "reserve", "t1", SLOT_FAIL="created").returncode, 1)
        r = self.refusal(p, 1)
        self.assertEqual((r["attempts"], r["reason"]), (1, "hook:created: failed on purpose"))
        took = datetime.fromisoformat(r["next"]) - datetime.fromisoformat(r["time"])
        self.assertEqual(took, timedelta(minutes=5))
        slot = self.slots / "1"
        head, events = out(slot, "rev-parse", "HEAD"), self.log()
        synced = slot / ".claude" / "settings.local.json"  # what a sync writes
        self.assertFalse(synced.exists())
        for task in ("t1", "t2"):  # the pause is not over: nobody touches the slot, whoever asks
            r = self.slots_cmd(p, "reserve", task)
            self.assertEqual(r.returncode, 1)
            self.assertIn(f"next try at {self.refusal(p, 1)['next']}", r.stderr)
            self.assertEqual(self.log(), events)  # no handler called: neither created nor reserved
            self.assertEqual(out(slot, "branch", "--show-current"), "")  # not switched: still detached
            self.assertEqual(out(slot, "rev-parse", "HEAD"), head)
            self.assertEqual(out(slot, "branch", "--list", f"task/{task}"), "")
            self.assertFalse(synced.exists())  # not synced
        self.assertEqual(self.refusal(p, 1)["attempts"], 1)

        self.pause_over(p, 1)
        self.assertEqual(self.slots_cmd(p, "reserve", "t1", SLOT_FAIL="created").returncode, 1)
        r = self.refusal(p, 1)
        self.assertEqual(r["attempts"], 2)
        self.assertEqual(datetime.fromisoformat(r["next"]) - datetime.fromisoformat(r["time"]), timedelta(minutes=10))
        self.assertEqual(self.created_count(), 2)

        self.pause_over(p, 1)
        r = self.slots_cmd(p, "reserve", "t1")
        self.assertIn("reserved slot 1 for t1", r.stdout, r.stderr)
        self.assertFalse(self.refusals(p, 1).exists())
        self.assertEqual(self.created_count(), 3)

    def test_after_the_pause_exactly_one_reserver_tries(self):
        """Reservers that come together once the pause is over: one asks slots:created again, the others wait."""
        p = self.proj(slots={"count": 1}, origin=False)  # no origin: no fetches racing for the same ref
        self.assertEqual(self.slots_cmd(p, "reserve", "t1", SLOT_FAIL="created").returncode, 1)
        self.pause_over(p, 1)
        env = p.env(**self.env(SLOT_FAIL="created", SLOT_SLOW="1.5"))
        client = [sys.executable, str(p.root / "_echo" / "client" / "echo.py"), "slots", "reserve"]
        runs = [subprocess.Popen([*client, f"t{k}"], cwd=p.root, env=env, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, encoding="utf-8") for k in (2, 3, 4)]
        answers = [r.communicate(timeout=120) for r in runs]
        self.assertEqual([r.returncode for r in runs], [1, 1, 1], answers)
        self.assertEqual(self.created_count(), 2)  # the first refusal and one more, not one per reserver
        self.assertEqual(self.refusal(p, 1)["attempts"], 2)
        for _, err in answers:  # each one is told to wait (the slot held, being prepared or paused)
            self.assertIsNotNone(module("slots.slots").wait_reason(err), err)

    def test_init_leaves_a_slot_a_reserver_is_preparing(self):
        """init claims a preparation as prepare does: a slot reserved and being prepared is not prepared beside it, so
        a refusal that comes later is never hidden by a ready mark."""
        p = self.proj(slots={"count": 1}, origin=False)
        run = self.started(p, "reserve", "t1", SLOT_FAIL="created", SLOT_SLOW="3")
        self.wait_for_preparation(p, run)
        r = self.slots_cmd(p, "init")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("(reserved, skipped)", r.stdout)
        run.communicate(timeout=120)
        self.assertEqual(run.returncode, 1)
        self.assertEqual(self.created_count(), 1)  # only the reserver's
        self.assertFalse(self.holder(p, 1).with_name("1.ready").exists())
        self.assertIn("slot 1: free, not prepared (hook:created: failed on purpose; 1 attempt",
                      self.slots_cmd(p, "status").stdout)

    def test_a_borrow_names_an_unprepared_slot_with_its_reason_and_next_try(self):
        p = self.proj(slots={"count": 1})
        self.assertEqual(self.slots_cmd(p, "reserve", "t1", SLOT_FAIL="created").returncode, 1)
        events = self.log()
        r = self.slots_cmd(p, "reserve", "arc-1", "--detach", "HEAD")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no slot is free now, the task waits: slot 1 is not prepared (hook:created: failed on purpose; "
                      f"1 attempt, the last at {self.refusal(p, 1)['time']}), next try at {self.refusal(p, 1)['next']}",
                      r.stderr)
        self.assertEqual(self.log(), events)  # a borrow prepares nothing
        self.pause_over(p, 1)
        r = self.slots_cmd(p, "reserve", "arc-1", "--detach", "HEAD")
        self.assertIn("no slot can take the task, none is taken (waiting will not help): slot 1 is not prepared "
                      "(hook:created", r.stderr)
        self.assertIn("(a borrow takes only a prepared slot)", r.stderr)

    def test_a_borrow_reads_the_slot_under_its_guard(self):
        """A manual preparation refused between a borrower's first look and its guard: the borrower, under the guard,
        finds the slot unprepared and in its pause, and leaves it untouched."""
        p = self.proj(slots={"count": 1})
        self.assertEqual(self.slots_cmd(p, "init").returncode, 0)
        slot_dir = self.slots / "1"
        head = out(slot_dir, "rev-parse", "HEAD")
        slots = module("slots.slots")
        s = slots.Slots(p.api("slots"))
        refused = []

        class Late:
            """The slot, whose guard is taken only after a manual preparation was refused."""

            def __init__(self, slot):
                self.slot = slot

            def __getattr__(self, name):
                return getattr(self.slot, name)

            def locked(self, wait=None):
                if not refused:
                    refused.append(test.slots_cmd(p, "prepare", "--slot", "1", SLOT_FAIL="created"))
                return self.slot.locked(wait)

        test, real = self, s.slot
        s.slot = lambda n: Late(real(n))
        with self.assertRaises(slots.SlotError) as e:
            slots.borrow_reserved(s, "arc-1", "HEAD")
        self.assertEqual(refused[0].returncode, 1, refused[0].stdout)
        self.assertIn("no slot is free now, the task waits: slot 1 is not prepared (hook:created: failed on purpose",
                      str(e.exception))
        self.assertFalse(self.holder(p, 1).exists())  # never claimed
        self.assertEqual(out(slot_dir, "rev-parse", "HEAD"), head)  # never switched
        self.assertNotIn("reserved", [x["point"] for x in self.log()])

    def test_a_killed_preparation_keeps_nobody_off_the_slot(self):
        """Its lock goes with its process; its record says it did not finish. reserve waits out that pause, a
        preparation by hand runs at once."""
        p = self.proj(slots={"count": 1}, origin=False)
        self.assertEqual(self.slots_cmd(p, "init", SLOT_FAIL="created").returncode, 1)
        run = self.started(p, "prepare", "--slot", "1", SLOT_SLOW="120")
        self.addCleanup(lambda: run.poll() is None and run.kill())
        self.wait_for_preparation(p, run)
        self.assertIn("slot 1: free, being prepared", self.slots_cmd(p, "status").stdout)
        r = self.slots_cmd(p, "prepare", "--slot", "1")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "slot 1: being prepared, skipped"), r.stderr)
        run.kill()
        run.communicate(timeout=60)
        events = self.log()

        self.assertIn("slot 1: free, not prepared (the preparation started at ", self.slots_cmd(p, "status").stdout)
        self.assertEqual(self.refusal(p, 1)["attempts"], 2)
        r = self.slots_cmd(p, "reserve", "t1")  # within the pause of the attempt that did not finish
        self.assertIn("no slot is free now, the task waits: slot 1 is not prepared (the preparation started at ",
                      r.stderr)
        self.assertEqual(self.log(), events)
        r = self.slots_cmd(p, "prepare", "--slot", "1")  # by hand: at once
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "slot 1: prepared"), r.stderr)
        self.assertFalse(self.refusals(p, 1).exists())
        self.assertIn("reserved slot 1 for t1", self.slots_cmd(p, "reserve", "t1").stdout)

    def test_a_preparation_by_hand_runs_at_the_dev_base(self):
        """prepare and init prepare the slot where reserve does, detached at the dev branch: never on the tip a
        released task left, nor on the older base a refused preparation left."""
        p = self.proj(slots={"count": 1})
        self.assertEqual(self.slots_cmd(p, "init").returncode, 0)
        slot = self.slots / "1"
        self.assertEqual(self.slots_cmd(p, "reserve", "t1").returncode, 0)
        self.commit(slot, "deps-of-t1.txt")  # the task's own dependencies, not dev's
        self.assertEqual(self.slots_cmd(p, "release", cwd=slot).returncode, 0)
        self.assertTrue((slot / "deps-of-t1.txt").exists())  # its tip stays checked out
        r = self.slots_cmd(p, "prepare", "--slot", "1", SLOT_HEAD="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.log()[-1]["head"], out(p.root, "rev-parse", "origin/main"))
        self.assertFalse((slot / "deps-of-t1.txt").exists())

        p.git("commit", "-q", "--allow-empty", "-m", "dev moves on")
        p.git("push", "-q", "origin", "main")
        self.assertEqual(self.slots_cmd(p, "prepare", "--slot", "1", SLOT_FAIL="created").returncode, 1)
        r = self.slots_cmd(p, "init", SLOT_HEAD="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.log()[-1]["head"], out(p.root, "rev-parse", "main"))
        self.assertFalse(self.refusals(p, 1).exists())

    def test_a_preparation_by_hand_leaves_uncommitted_changes(self):
        p = self.proj(slots={"count": 1})
        self.assertEqual(self.slots_cmd(p, "init").returncode, 0)
        slot = self.slots / "1"
        tracked = out(slot, "ls-files").splitlines()[0]
        (slot / tracked).write_text("changed by hand\n", encoding="utf-8")
        events = self.log()
        r = self.slots_cmd(p, "prepare", "--slot", "1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("slot 1 has uncommitted changes", r.stderr)
        self.assertEqual(self.log(), events)  # slots:created not asked
        self.assertEqual((slot / tracked).read_text(encoding="utf-8"), "changed by hand\n")
        self.assertFalse(self.refusals(p, 1).exists())

    def test_the_pause_doubles_up_to_an_hour(self):
        slots = module("slots.slots")
        self.assertEqual([slots.pause(k) // timedelta(minutes=1) for k in range(1, 7)], [5, 10, 20, 40, 60, 60])

    def test_preparation_runs_at_the_base_before_the_task_branch(self):
        """A refusal leaves no task branch to roll back: the slot is prepared detached at the base, then moved."""
        p = self.proj(slots={"count": 1})
        base = out(p.root, "rev-parse", "origin/main")
        r = self.slots_cmd(p, "reserve", "t1", SLOT_FAIL="created", SLOT_HEAD="1")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.log()[-1]["head"], base)
        self.assertEqual(out(self.slots / "1", "branch", "--list", "task/t1"), "")
        self.pause_over(p, 1)
        r = self.slots_cmd(p, "reserve", "t1", SLOT_HEAD="1")
        self.assertIn("reserved slot 1 for t1", r.stdout, r.stderr)
        created, reserved = self.log()[-2:]
        self.assertEqual((created["point"], created["head"]), ("created", base))
        self.assertEqual(reserved["point"], "reserved")
        self.assertEqual(out(self.slots / "1", "branch", "--show-current"), "task/t1")

    def test_a_dirty_slot_is_no_reason_to_wait(self):
        p = self.proj(slots={"count": 1})
        self.assertEqual(self.slots_cmd(p, "init").returncode, 0)
        slot = self.slots / "1"
        tracked = out(slot, "ls-files").splitlines()[0]
        (slot / tracked).write_text("changed by hand\n", encoding="utf-8")
        r = self.slots_cmd(p, "reserve", "t1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no slot can take the task, none is taken (waiting will not help): slot 1 has uncommitted "
                      "changes", r.stderr)
        self.assertIsNone(module("slots.slots").wait_reason(r.stderr))
        self.assertFalse(self.refusals(p, 1).exists())  # no preparation was tried

    def park_without_echo(self, p, n: int) -> str:
        """Slot n made and left free at a commit with no _echo/client (as echo 1's commits are) -> that commit."""
        self.assertEqual(self.slots_cmd(p, "init").returncode, 0)
        slot = self.slots / str(n)
        out(slot, "rm", "-r", "-q", "_echo/client")
        out(slot, "commit", "-q", "--no-verify", "-m", "no echo")  # a fixture commit: the slot's guard is not tested
        return out(slot, "rev-parse", "HEAD")

    def test_a_slot_left_without_echo_takes_the_next_task(self):
        """A free slot stands where its last holder left it; reserve moves it to the task's branch before the sync."""
        p = self.proj(slots={"count": 1})
        self.park_without_echo(p, 1)
        r = self.slots_cmd(p, "reserve", "t1")
        self.assertIn("reserved slot 1 for t1: branch task/t1 from origin/main", r.stdout, r.stderr)
        slot1 = self.slots / "1"
        self.assertTrue((slot1 / "_echo" / "client" / "echo.py").is_file())
        self.assertTrue((slot1 / ".claude" / "settings.local.json").is_file())  # synced on the task's checkout

    def test_a_free_slot_drops_the_untracked_leftovers_of_its_last_checkout(self):
        """What the last checkout ignored and the task's branch does not is nobody's work: it goes; caches stay."""
        p = self.proj(slots={"count": 1})
        self.assertEqual(self.slots_cmd(p, "init").returncode, 0)
        slot = self.slots / "1"
        (slot / ".gitignore").write_text("left/\ncache/\n", encoding="utf-8")
        out(slot, "add", ".gitignore")
        out(slot, "commit", "-q", "--no-verify", "-m", "an older checkout ignores left/")
        (slot / "left").mkdir()
        (slot / "left" / "base.json").write_text("{}", encoding="utf-8")
        (slot / "stray.txt").write_text("x", encoding="utf-8")  # untracked in a free slot: nobody's
        out(slot, "update-index", "--refresh")
        r = self.slots_cmd(p, "reserve", "t1")
        self.assertIn("reserved slot 1 for t1", r.stdout, r.stderr)
        self.assertFalse((slot / "left").exists())
        self.assertFalse((slot / "stray.txt").exists())
        self.assertEqual(out(slot, "status", "--porcelain"), "")

    def test_a_branch_without_echo_is_refused_as_such(self):
        p = self.proj(slots={"count": 1})
        commit = self.park_without_echo(p, 1)
        out(self.slots / "1", "push", "-q", "origin", f"{commit}:refs/heads/old")
        r = self.slots_cmd(p, "reserve", "t1", "--base", "old")
        self.assertEqual(r.returncode, 1)
        self.assertIn("task/t1 has no _echo/client/echo.py: echo cannot run in a slot at it", r.stderr)
        self.assertNotIn("are taken", r.stderr)  # a broken branch is no lack of slots: nobody waits for it
        self.assertIn("slot 1: free", self.slots_cmd(p, "status").stdout)
        self.assertEqual(out(self.slots / "1", "branch", "--list", "task/t1"), "")
        self.assertIn("reserved slot 1 for t2", self.slots_cmd(p, "reserve", "t2").stdout)  # main still works

    def test_a_rewrite_with_the_same_blob_leaves_the_slot_clean(self):
        """Under core.autocrlf a tracked file checked out with CRLF and rewritten with LF (sync's way) is no change."""
        p = self.proj(slots={"count": 1})
        p.write("same.md", "one\ntwo\n")
        p.write("changed.md", "one\n")
        p.git("add", "same.md", "changed.md")
        p.git("commit", "-q", "-m", "agent files")
        p.git("push", "-q", "origin", "main")
        self.assertEqual(self.slots_cmd(p, "reserve", "t1").returncode, 0)
        slot1 = self.slots / "1"
        out(slot1, "config", "core.autocrlf", "true")
        for name in ("same.md", "changed.md"):
            (slot1 / name).unlink()
            out(slot1, "checkout", "--", name)  # CRLF now
        (slot1 / "same.md").write_bytes(b"one\ntwo\n")
        (slot1 / "changed.md").write_bytes(b"other\n")
        self.assertIn(" M same.md", out(slot1, "status", "--porcelain"))
        module("slots.slots").Slots(p.api("slots")).settle(1)
        self.assertEqual(out(slot1, "status", "--porcelain"), "M changed.md")  # a real change stays one
        self.assertEqual(out(slot1, "diff", "--cached", "--name-only"), "")  # nothing staged

    def test_each_reservation_gets_a_fresh_opaque_id(self):
        p = self.proj()
        self.assertEqual(self.slots_cmd(p, "reserve", "t1").returncode, 0)
        first = json.loads(self.holder(p, 1).read_text(encoding="utf-8"))
        self.assertEqual(self.slots_cmd(p, "release", "--slot", "1").returncode, 0)
        self.assertEqual(self.slots_cmd(p, "reserve", "t1").returncode, 0)
        self.assertNotEqual(first["id"], json.loads(self.holder(p, 1).read_text(encoding="utf-8"))["id"])

    def test_release_waits_for_the_slots_guard(self):
        p = self.proj()
        self.assertEqual(self.slots_cmd(p, "reserve", "t1").returncode, 0)
        with self.lock(p, 1):
            release = subprocess.Popen([sys.executable, str(p.root / "_echo/client/echo.py"), "slots", "release",
                                        "--slot", "1"], cwd=p.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True, encoding="utf-8", env=p.env())
            time.sleep(0.5)
            self.assertIsNone(release.poll())  # waiting for the guard, not detaching
            self.assertTrue(self.holder(p, 1).exists())
        release.communicate(timeout=60)
        self.assertEqual(release.returncode, 0)
        self.assertFalse(self.holder(p, 1).exists())

    def test_reserve_and_borrow_skip_a_busy_slot(self):
        p = self.proj()
        self.assertEqual(self.slots_cmd(p, "init").returncode, 0)
        with self.lock(p, 1):
            r = self.slots_cmd(p, "reserve", "t1")
            self.assertIn("reserved slot 2 for t1", r.stdout, r.stderr)
        self.slots_cmd(p, "release", "--slot", "2")
        with self.lock(p, 1):
            r = self.slots_cmd(p, "reserve", "t2", "--detach", "HEAD")
            self.assertIn("reserved slot 2 for t2", r.stdout, r.stderr)

    def test_a_damaged_holder_is_reported_and_force_recovers_it(self):
        p = self.proj()
        self.assertEqual(self.slots_cmd(p, "reserve", "t1").returncode, 0)
        self.holder(p, 1).write_text("{}", encoding="utf-8")
        self.assertIn("reservation unreadable", self.slots_cmd(p, "status").stdout)
        self.assertIn("slots:guard: slot 1: slot 1's reservation is incomplete", self.pre_commit(p, self.slots / "1").stderr)
        r = self.slots_cmd(p, "release", "--slot", "1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--force", r.stderr)
        self.assertTrue(self.holder(p, 1).exists())
        self.assertEqual(self.slots_cmd(p, "release", "--slot", "1", "--force").returncode, 0)
        self.assertFalse(self.holder(p, 1).exists())

    def test_a_late_pr_after_does_not_free_the_next_reservation(self):
        p = self.proj()
        self.assertEqual(self.slots_cmd(p, "reserve", "t1").returncode, 0)
        self.assertEqual(self.slots_cmd(p, "release", "--slot", "1").returncode, 0)
        self.assertEqual(self.slots_cmd(p, "reserve", "t2").returncode, 0)
        r = p.run("hook", "after", "task/t1", cwd=self.slots / "1", env=self.env())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.holder(p, 1).exists())  # t2's reservation stays
        r = p.run("hook", "after", "task/t2", cwd=self.slots / "1", env=self.env())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.holder(p, 1).exists())

    def test_a_slot_switching_back_to_a_branch_tracking_the_old_hook_syncs_again(self):
        p, old_group = self.old_hook_proj()
        r = self.slots_cmd(p, "reserve", "t1", "--base", "new")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.slots_cmd(p, "release", "--slot", "1", "--force")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.slots_cmd(p, "reserve", "t2")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("reserved slot 1 for t2", r.stdout)
        slot1 = self.slots / "1"
        doc = json.loads((slot1 / ".codex/hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["hooks"]["SessionStart"], old_group)
        self.assertEqual(out(slot1, "status", "--porcelain"), "",
                         out(slot1, "diff", "--", ".codex/hooks.json"))

    def test_a_local_edit_of_the_restored_hook_is_still_refused_by_sync(self):
        p, _ = self.old_hook_proj()
        self.assertEqual(self.slots_cmd(p, "reserve", "t1", "--base", "new").returncode, 0)
        self.assertEqual(self.slots_cmd(p, "release", "--slot", "1", "--force").returncode, 0)
        self.assertEqual(self.slots_cmd(p, "reserve", "t2").returncode, 0)
        slot1 = self.slots / "1"
        hook = slot1 / ".codex/hooks.json"
        doc = json.loads(hook.read_text(encoding="utf-8"))
        doc["hooks"]["SessionStart"][0]["hooks"][0]["command"] = 'edited -c "x"'
        hook.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8", newline="\n")
        slots_mod = module("slots.slots")
        with self.assertRaisesRegex(slots_mod.SlotError, "changed since echo wrote it"):
            slots_mod.Slots(p.api("slots")).sync(1, "task/t2")

    def test_a_reserved_handler_may_write_the_slot(self):
        """slots:reserved runs outside the guard: a write under the slot's guard, bound to the reservation, passes."""
        p = self.proj()
        r = self.slots_cmd(p, "reserve", "t1", SLOT_WRITE="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.slots / "1" / "written.txt").read_text(encoding="utf-8"), "1")
