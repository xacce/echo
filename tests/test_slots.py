import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from echo_lib import slots as slotstate
from echo_lib.install import install
from tests.helpers import git, tags

SOURCE = Path(__file__).resolve().parent.parent

FAKE_GH = """import json, os, sys
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if os.environ.get("FAKE_GH_FAIL"):
    print("gh: no permission", file=sys.stderr); sys.exit(1)
if os.environ.get("FAKE_GH_TOKENS"):
    with open(os.environ["FAKE_GH_TOKENS"], "a", encoding="utf-8") as f:
        f.write(json.dumps([sys.argv[1:3], os.environ.get("GH_TOKEN")]) + "\\n")
if sys.argv[1:3] == ["auth", "token"]:
    if sys.argv[4] not in os.environ.get("FAKE_GH_USERS", "").split(","):
        print("no oauth token found for github.com account " + sys.argv[4], file=sys.stderr); sys.exit(1)
    print("tok-" + sys.argv[4]); sys.exit(0)
if sys.argv[1:3] == ["pr", "view"] and os.environ.get("FAKE_GH_VIEW_FAIL"):
    print("GraphQL: Could not resolve to a Repository", file=sys.stderr); sys.exit(1)
if sys.argv[1:3] == ["pr", "view"]:
    if "FAKE_GH_VIEW" not in os.environ:
        print("no pull requests found", file=sys.stderr); sys.exit(1)
    print(os.environ["FAKE_GH_VIEW"])
else:
    print("https://example.test/pr/1")
"""

SLOT_LOG = """import json, os, sys
if os.environ.get("SLOT_FAIL") == os.environ["ECHO_TRIGGER"]:
    print("failed on purpose"); sys.exit(1)
keys = {"slot": "ECHO_SLOT", "path": "ECHO_SLOT_PATH", "main": "ECHO_MAIN_PATH", "task": "ECHO_TASK", "branch": "ECHO_BRANCH"}
entry = {"trigger": os.environ["ECHO_TRIGGER"], **{k: os.environ[v] for k, v in keys.items()}, "cwd": os.getcwd()}
with open(os.environ["SLOT_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(entry) + "\\n")
"""


def out(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


class SlotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # the installed and pushed repo is made once (git add and commit of the install take seconds); each test copies it
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        cls.template = Path(tmp.name).resolve()
        origin, repo = cls.template / "origin.git", cls.template / "repo"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
            git(repo, "config", k, v)
        install(SOURCE, repo, ["slots"])
        with (repo / "CLAUDE.md").open("a", encoding="utf-8") as f:
            f.write("echo-slots: 2\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "echo")
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "-q", "-u", "origin", "main")
        git(repo, "remote", "set-head", "origin", "main")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()  # TEMP may be an 8.3 short path; git reports long ones
        self.origin = self.tmp / "origin.git"
        self.repo = self.tmp / "repo"
        shutil.copytree(self.template / "origin.git", self.origin)
        shutil.copytree(self.template / "repo", self.repo)
        git(self.repo, "remote", "set-url", "origin", str(self.origin))
        (self.tmp / "fake_gh.py").write_text(FAKE_GH, encoding="utf-8")
        self.log = self.tmp / "gh.log"
        self.slots = self.tmp / "repo.slots"

    def script(self, name: str, *args: str, cwd: Path | None = None, **env) -> subprocess.CompletedProcess:
        e = {**os.environ, "ECHO_GH": str(self.tmp / "fake_gh.py"), "FAKE_GH_LOG": str(self.log), **env}
        return subprocess.run([sys.executable, str((cwd or self.repo) / "_echo/echo.py"), "run", name, *args],
                              cwd=cwd or self.repo, capture_output=True, text=True, env=e)

    def slots_cmd(self, *args: str, cwd: Path | None = None, **env) -> subprocess.CompletedProcess:
        return self.script("slots", *args, cwd=cwd, **env)

    def pr_cmd(self, *args: str, cwd: Path | None = None, **env) -> subprocess.CompletedProcess:
        return self.script("pr", *args, cwd=cwd, **env)

    def commit(self, where: Path, name: str) -> subprocess.CompletedProcess:
        (where / name).write_text("work\n", encoding="utf-8")
        git(where, "add", name)
        return subprocess.run(["git", "-C", str(where), "commit", "-q", "-m", name], capture_output=True, text=True)

    def test_a_slot_carries_many_tags_and_serves_each(self):
        """slot_tags: a slot carries any number of tags; Work (the tasks') is every slot's unless named; a shared slot
        goes to whoever reserves it first, an ARC-only one never to a task."""
        cfg = lambda: json.loads((self.repo / "_echo/config.json").read_text(encoding="utf-8"))  # noqa: E731
        self.assertIn("slot 1: Work\nslot 2: Work", self.slots_cmd("tags").stdout)
        self.assertEqual(self.slots_cmd("tags", "ARC", "all").returncode, 0)
        r = self.slots_cmd("tags", "Work", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("slot 1: ARC Work\nslot 2: ARC", r.stdout)
        self.assertEqual(cfg()["slot_tags"], {"ARC": "all", "Work": [1]})
        self.assertEqual(self.slots_cmd("init").returncode, 0)
        self.assertEqual(self.slots_cmd("reserve", "t1").returncode, 0)
        r = self.slots_cmd("reserve", "t2")
        self.assertEqual(r.returncode, 1)
        self.assertIn("all slots are taken, the task cannot start now (1: t1)", r.stderr)
        r = self.slots_cmd("reserve", "arc-1", "--detach", "HEAD", "--tag", "ARC")
        self.assertIn("reserved slot 2 for arc-1", r.stdout)
        self.assertIn("slot 2 [ARC]: reserved: arc-1", self.slots_cmd("status").stdout)
        r = self.slots_cmd("reserve", "arc-2", "--detach", "HEAD", "--tag", "ARC")
        self.assertIn("all slots of the tag ARC are taken, the task cannot start now (1: t1, 2: arc-1)", r.stderr)
        self.assertEqual(self.slots_cmd("release", "--slot", "1", "--force").returncode, 0)
        r = self.slots_cmd("reserve", "arc-2", "--detach", "HEAD", ECHO_SLOT_TAG="ARC")
        self.assertIn("reserved slot 1 for arc-2", r.stdout)  # shared with the tasks: ARC took it first
        self.assertIn("slot 1 [ARC Work]: reserved: arc-2", self.slots_cmd("status").stdout)
        self.assertIn("all slots are taken, the task cannot start now (1: arc-2)", self.slots_cmd("reserve", "t2").stderr)
        self.assertIn("no slot has the tag Other", self.slots_cmd("reserve", "x", "--detach", "HEAD", ECHO_SLOT_TAG="Other").stderr)
        self.assertEqual(self.slots_cmd("tags", "Work", "none").returncode, 0)
        self.assertEqual(self.slots_cmd("tags", "ARC", "none").returncode, 0)
        self.assertEqual(cfg()["slot_tags"], {})
        self.assertIn("slot 1: Work\nslot 2: Work", self.slots_cmd("tags").stdout)

    def test_bad_slot_tags_are_refused_and_not_kept(self):
        """tags: bad slots, a slot over the count, the old count form in the config: refused, the config unchanged."""
        for spec, said in (("3", "names slots [3], there are 2"), ("2-1", "bad range '2-1'"), ("x", "bad slots 'x'"),
                           ("1,", "bad slots '1,'")):
            r = self.slots_cmd("tags", "ARC", spec)
            self.assertEqual(r.returncode, 1, spec)
            self.assertIn(said, r.stderr)
        self.assertNotIn("slot_tags", json.loads((self.repo / "_echo/config.json").read_text(encoding="utf-8")))
        self.assertIn("usage: tags [TAG SLOTS]", self.slots_cmd("tags", "ARC").stderr)
        p = self.repo / "_echo/config.json"
        p.write_text(json.dumps({**json.loads(p.read_text(encoding="utf-8")), "slot_tags": {"TestsOnly": 2}}),
                     encoding="utf-8")
        r = self.slots_cmd("status")
        self.assertEqual(r.returncode, 1)
        self.assertIn("slot_tags: TestsOnly must be \"all\" or a list of slot numbers, not 2", r.stderr)

    def test_full_cycle(self):
        r = self.pr_cmd("start", "t1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("reserved slot 1 for t1: branch task/t1 from origin/main", r.stdout)
        slot1 = self.slots / "1"
        self.assertEqual(out(slot1, "branch", "--show-current"), "task/t1")
        self.assertEqual(self.slots_cmd("reserve", "t2").returncode, 0)
        r = self.slots_cmd("reserve", "t3")
        self.assertEqual(r.returncode, 1)
        self.assertIn("all slots are taken, the task cannot start now (1: t1, 2: t2)", r.stderr)
        self.assertIn("slot 1: reserved: t1 on task/t1", self.slots_cmd("status").stdout)

        r = self.commit(slot1, "feature.txt")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = subprocess.run(["git", "-C", str(slot1), "push", "-q", "origin", "task/t1"], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)  # a hand push from a slot is blocked
        self.assertIn("push of task/t1 only through", r.stdout + r.stderr)
        self.assertNotIn("task/t1", out(self.origin, "ls-remote", "--heads", "."))
        self.assertEqual(subprocess.run(["git", "-C", str(self.repo), "push", "-q", "origin", "main"],
                                        capture_output=True).returncode, 0)  # outside slots pushes pass

        r = self.pr_cmd("open", "--title", "Feature", "--body", "Adds it.", cwd=slot1)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("https://example.test/pr/1", r.stdout)
        self.assertEqual([json.loads(l) for l in self.log.read_text(encoding="utf-8").splitlines()][-1],
                         ["pr", "create", "--base", "main", "--head", "task/t1", "--title", "Feature",
                          "--body", "Adds it.\n\n<!-- echo-pr: branch=task/t1 -->"])
        self.assertIn("refs/heads/task/t1", out(self.origin, "ls-remote", "--heads", "."))
        self.assertEqual(out(slot1, "branch", "--list", "task/t1"), "")
        self.assertEqual(out(slot1, "branch", "--show-current"), "")
        self.assertIn("slot 1: free", self.slots_cmd("status").stdout)

        r = self.slots_cmd("reserve", "t3")
        self.assertIn("reserved slot 1 for t3", r.stdout)
        self.assertEqual(out(slot1, "log", "-1", "--format=%s"), "echo")  # fresh branch from main

    def test_base_branch_keep_slot_and_continue(self):
        subprocess.run(["git", "-C", str(self.repo), "push", "-q", "origin", "main:refs/heads/chain/x"], check=True,
                       env={**os.environ, "ECHO_PR_PUSH": "1"})
        r = self.pr_cmd("start", "t1", "--base", "chain/x")
        self.assertIn("branch task/t1 from origin/chain/x", r.stdout, r.stderr)
        slot1 = self.slots / "1"
        self.commit(slot1, "a.txt")
        r = self.pr_cmd("open", "--title", "A", cwd=slot1, ECHO_PR_KEEP_SLOT="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(self.log.read_text(encoding="utf-8").splitlines()[-1])[2:4], ["--base", "chain/x"])
        self.assertIn("slot 1: reserved: t1 on task/t1", self.slots_cmd("status").stdout)  # kept
        self.slots_cmd("release", "--force", cwd=slot1)
        r = self.slots_cmd("reserve", "t1", "--base", "chain/x")
        self.assertIn("branch task/t1 continued from origin/task/t1", r.stdout, r.stderr)
        self.assertEqual(out(slot1, "log", "-1", "--format=%s"), "a.txt")

    def test_reserve_starts_from_the_dev_branch(self):
        (self.repo / "_echo/config.json").write_text('{"branches": {"dev": "develop", "staging": "no-such-staging"}}', encoding="utf-8")
        git(self.repo, "push", "-q", "origin", "main:refs/heads/develop")  # the guard knows develop is shared now
        r = self.pr_cmd("start", "t1")
        self.assertIn("reserved slot 1 for t1: branch task/t1 from origin/develop", r.stdout, r.stderr)
        self.assertEqual(self.slots_cmd("release", "--force", "--slot", "1").returncode, 0)
        r = self.pr_cmd("start", "t2", "--base", "main")  # an explicit base never reads the dev branch
        self.assertIn("branch task/t2 from origin/main", r.stdout, r.stderr)

    def test_missing_dev_branch_stops_the_start(self):
        (self.repo / "_echo/config.json").write_text('{"branches": {"dev": "develop", "staging": "no-such-staging"}}', encoding="utf-8")
        r = self.pr_cmd("start", "t1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the dev branch 'develop' (`branches.dev` in _echo/config.json) is not on origin", r.stderr)
        self.assertIn("slot 1: free", self.slots_cmd("status").stdout)
    def test_without_origin_a_local_branch_is_continued(self):
        git(self.repo, "remote", "remove", "origin")
        git(self.repo, "branch", "chain/x")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "main moves on")
        r = self.slots_cmd("reserve", "t1", "--branch", "chain/x")
        self.assertIn("reserved slot 1 for t1: branch chain/x continued", r.stdout, r.stderr)
        self.assertEqual(out(self.slots / "1", "log", "-1", "--format=%s"), "echo")  # its own commit, not main's

    def test_guard_and_release(self):
        self.slots_cmd("reserve", "t1")
        slot1 = self.slots / "1"
        self.assertIn("released slot 1; branch task/t1 kept", self.slots_cmd("release", cwd=slot1).stdout)
        r = self.commit(slot1, "x.txt")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("slot 1 is not reserved", r.stdout + r.stderr)
        r = self.slots_cmd("reserve", "t2")
        self.assertIn("reserved slot 2", r.stdout)  # slot 1 is dirty after the blocked commit, so it is skipped
        self.slots_cmd("release", "--slot", "2")
        git(slot1, "reset", "-q", "--hard")

        self.assertIn("reserved slot 1", self.slots_cmd("reserve", "t4").stdout)
        git(slot1, "switch", "-q", "-c", "elsewhere")
        r = self.commit(slot1, "y.txt")
        self.assertIn("reserved for task/t4, but the commit is on elsewhere", r.stdout + r.stderr)
        git(slot1, "switch", "-q", "task/t4")

        self.assertEqual(self.commit(slot1, "z.txt").returncode, 0)
        (slot1 / "dirty.txt").write_text("x\n", encoding="utf-8")
        r = self.pr_cmd("open", "--title", "T", cwd=slot1)
        self.assertIn("uncommitted changes", r.stderr)
        r = self.slots_cmd("release", cwd=slot1)
        self.assertIn("--force", r.stderr)
        (slot1 / "dirty.txt").unlink()
        r = self.pr_cmd("open", "--title", "T", cwd=slot1, FAKE_GH_FAIL="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("gh: no permission", r.stderr)
        self.assertIn("slot 1: reserved", self.slots_cmd("status").stdout)
        (slot1 / "dirty.txt").write_text("x\n", encoding="utf-8")
        self.assertEqual(self.slots_cmd("release", "--force", cwd=slot1).returncode, 0)
        self.assertFalse((slot1 / "dirty.txt").exists())

    @tags("cpu-low")
    def test_release_with_expectations_leaves_another_tasks_reservation(self):
        """A stale caller naming its own reservation never resets another task's worktree and reservation."""
        self.assertEqual(self.slots_cmd("reserve", "t1").returncode, 0)
        slot1 = self.slots / "1"
        (slot1 / "dirty.txt").write_text("keep\n", encoding="utf-8")
        r = self.slots_cmd("release", "--force", "--expect-task", "t2", "--expect-branch", "task/t2", cwd=slot1)
        self.assertEqual(r.returncode, 3)
        self.assertIn("reserved for t1 on task/t1", r.stdout)
        self.assertTrue((slot1 / "dirty.txt").exists())  # its work is untouched
        self.assertIn("slot 1: reserved: t1 on task/t1", self.slots_cmd("status").stdout)  # nor its reservation
        r = self.slots_cmd("release", "--force", "--expect-task", "t1", "--expect-branch", "task/t1", cwd=slot1)
        self.assertEqual(r.returncode, 0)
        self.assertFalse((slot1 / "dirty.txt").exists())
        self.assertIn("slot 1: free", self.slots_cmd("status").stdout)

    @tags("cpu-low")
    def test_release_with_expectations_on_a_free_slot_leaves_it(self):
        r = self.slots_cmd("release", "--force", "--slot", "1", "--expect-task", "t1", "--expect-branch", "task/t1")
        self.assertEqual(r.returncode, 3)
        self.assertIn("slot 1 is free", r.stdout)

    def test_main_checkout_commits_pass_and_count_default(self):
        self.assertEqual(self.commit(self.repo, "direct.txt").returncode, 0)
        (self.repo / "CLAUDE.md").write_text("Before any task, read `_echo/index.md` and follow it.\n", encoding="utf-8")
        lines = self.slots_cmd("status").stdout.splitlines()
        self.assertEqual([l[:6] for l in lines if l[:6] in ("slot 1", "slot 2", "slot 3", "slot 4")],
                         ["slot 1", "slot 2", "slot 3"])
        r = self.pr_cmd("open", "--title", "T")
        self.assertIn("not on a task branch (on main)", r.stderr)

    def bind_slot_script(self) -> None:
        (self.repo / "_echo/scripts/slot_log.py").write_text(SLOT_LOG, encoding="utf-8")
        for event in ("slot-created", "slot-reserved", "slot-released"):
            r = subprocess.run([sys.executable, str(self.repo / "_echo/echo.py"), "trigger", "add", f"echo:{event}",
                                "scripts/slot_log.py"], cwd=self.repo, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "slot scripts")
        git(self.repo, "push", "-q", "origin", "main")

    def slot_log(self) -> list[dict]:
        p = self.tmp / "slot.log"
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def test_slot_scripts(self):
        self.assertIn("slot scripts: none; add one with", self.slots_cmd("status").stdout)
        self.bind_slot_script()
        env = {"SLOT_LOG": str(self.tmp / "slot.log")}
        self.assertIn("echo:slot-created scripts/slot_log.py", self.slots_cmd("status", **env).stdout)

        r = self.pr_cmd("start", "t1", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        slot1 = (self.slots / "1").resolve()
        created, reserved = self.slot_log()
        self.assertEqual(created, {"trigger": "echo:slot-created", "slot": "1", "path": str(self.slots / "1"),
                                   "main": str(self.repo), "task": "", "branch": "", "cwd": str(slot1)})
        self.assertEqual((reserved["trigger"], reserved["task"], reserved["branch"]),
                         ("echo:slot-reserved", "t1", "task/t1"))
        self.assertEqual(self.slots_cmd("release", cwd=slot1, **env).returncode, 0)
        self.assertEqual(self.slot_log()[-1]["trigger"], "echo:slot-released")

        self.slots_cmd("reserve", "t2", **env)  # slot 1 is prepared already: no second slot-created
        self.assertEqual([e["trigger"] for e in self.slot_log()[3:]], ["echo:slot-reserved"])
        self.slots_cmd("release", "--slot", "1", **env)

        r = self.slots_cmd("reserve", "t3", SLOT_FAIL="echo:slot-reserved", **env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("slot 1 not reserved, echo:slot-reserved failed:\nscripts/slot_log.py: failed on purpose",
                      r.stderr)
        self.assertIn("slot 1: free", self.slots_cmd("status").stdout)
        self.assertEqual(out(slot1, "branch", "--list", "task/t3"), "")

        r = self.slots_cmd("reserve", "t4", SLOT_FAIL="echo:slot-released", **env)
        r = self.slots_cmd("release", cwd=slot1, SLOT_FAIL="echo:slot-released", **env)
        self.assertEqual(r.returncode, 0)
        self.assertIn("warning: echo:slot-released failed (the slot is free)", r.stderr)
        self.assertIn("slot 1: free", self.slots_cmd("status").stdout)

    def test_status_shows_a_slot_held_by_a_suspended_chain(self):
        install(SOURCE, self.repo, ["tasks"])
        tasks = lambda *a: self.script("tasks", *a, ECHO_TASK_SCOPE="")  # noqa: E731
        for title in ("API", "Login"):
            tasks("add", title, "--field", "agent=claude", "--field", "model=m",
                  *(["--dep", "1"] if title == "Login" else []))
        tasks("release", "2")
        self.assertEqual(self.slots_cmd("reserve", "t1").returncode, 0)
        self.assertNotIn("suspended", self.slots_cmd("status").stdout)
        tasks("chain", "2", "suspend")
        self.assertIn("slot 1: reserved: t1 on task/t1 since", self.slots_cmd("status").stdout)
        self.assertIn(", held by suspended chain #2", self.slots_cmd("status").stdout)
        tasks("chain", "2", "resume")
        self.assertNotIn("suspended", self.slots_cmd("status").stdout)

    def test_failed_preparation_keeps_the_slot(self):
        self.bind_slot_script()
        env = {"SLOT_LOG": str(self.tmp / "slot.log")}
        r = self.slots_cmd("reserve", "t1", SLOT_FAIL="echo:slot-created", **env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("slot 1 is not prepared, echo:slot-created failed", r.stderr)
        self.assertIn("slot 2 is not prepared", r.stderr)
        self.assertTrue((self.slots / "1").is_dir())  # never deleted
        self.assertIn("slot 1: free, not prepared", self.slots_cmd("status").stdout)
        self.assertEqual(self.slots_cmd("init", SLOT_FAIL="echo:slot-created", **env).returncode, 1)

        r = self.slots_cmd("prepare", "--slot", "2", **env)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "slot 2: prepared"))
        r = self.slots_cmd("reserve", "t1", **env)
        self.assertIn("reserved slot 1 for t1", r.stdout)  # slot 1 prepared on the way
        self.assertIn("slot 2: free  ", self.slots_cmd("status").stdout)
        r = self.slots_cmd("prepare", **env)
        self.assertIn("slot 1: reserved, skipped\nslot 2: prepared", r.stdout)

    @tags("disk-mid")
    def test_reserve_gives_each_reservation_a_fresh_opaque_id(self):
        """The same task and branch reserved again is another reservation: the holder's id says which."""
        self.assertEqual(self.slots_cmd("init").returncode, 0)
        self.assertEqual(self.slots_cmd("reserve", "t1").returncode, 0)
        holder = self.repo / ".git" / "echo-slots" / "1.json"
        first = json.loads(holder.read_text(encoding="utf-8"))
        self.assertTrue(first["id"])
        self.assertEqual(self.slots_cmd("release", "--slot", "1").returncode, 0)
        self.assertEqual(self.slots_cmd("reserve", "t1").returncode, 0)
        second = json.loads(holder.read_text(encoding="utf-8"))
        self.assertNotEqual(first["id"], second["id"])

    @tags("disk-mid")
    def test_release_waits_for_the_slots_guard(self):
        """A writer holding the slot's guard keeps the release out: no detach under a running write."""
        self.assertEqual(self.slots_cmd("init").returncode, 0)
        self.assertEqual(self.slots_cmd("reserve", "t1").returncode, 0)
        holder = self.repo / ".git" / "echo-slots" / "1.json"
        with slotstate.slot_of(self.slots / "1").locked():
            release = subprocess.Popen([sys.executable, "_echo/echo.py", "run", "slots", "release", "--slot", "1"],
                                       cwd=self.repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                       encoding="utf-8")
            time.sleep(0.4)
            self.assertIsNone(release.poll())  # waiting for the guard, not detaching
            self.assertTrue(holder.exists())
        release.communicate(timeout=30)
        self.assertEqual(release.returncode, 0)
        self.assertFalse(holder.exists())

    @tags("disk-mid")
    def test_reserve_skips_a_busy_slot_and_takes_the_next(self):
        self.assertEqual(self.slots_cmd("init").returncode, 0)
        with slotstate.slot_of(self.slots / "1").locked():
            r = self.slots_cmd("reserve", "t1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("reserved slot 2 for t1", r.stdout)

    @tags("disk-mid")
    def test_borrow_skips_a_busy_slot(self):
        self.assertEqual(self.slots_cmd("init").returncode, 0)
        with slotstate.slot_of(self.slots / "1").locked():
            r = self.slots_cmd("reserve", "t1", "--detach", "HEAD")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("reserved slot 2 for t1", r.stdout)

    @tags("disk-mid")
    def test_a_damaged_holder_is_reported_and_force_recovers_it(self):
        self.assertEqual(self.slots_cmd("init").returncode, 0)
        self.assertEqual(self.slots_cmd("reserve", "t1").returncode, 0)
        holder = self.repo / ".git" / "echo-slots" / "1.json"
        holder.write_text("{}", encoding="utf-8")
        self.assertIn("reservation unreadable", self.slots_cmd("status").stdout)
        r = self.slots_cmd("release", "--slot", "1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("--force", r.stderr)
        self.assertTrue(holder.exists())
        r = self.slots_cmd("release", "--slot", "1", "--force")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(holder.exists())

    @tags("disk-mid")
    def test_a_delayed_release_does_not_free_the_next_reservation(self):
        self.assertEqual(self.slots_cmd("init").returncode, 0)
        self.assertEqual(self.slots_cmd("reserve", "t1").returncode, 0)
        holder = self.repo / ".git" / "echo-slots" / "1.json"
        self.assertEqual(self.slots_cmd("release", "--slot", "1").returncode, 0)
        self.assertEqual(self.slots_cmd("reserve", "t2").returncode, 0)
        new_id = json.loads(holder.read_text(encoding="utf-8"))["id"]
        r = self.script("slots", "after-pr", cwd=self.slots / "1", ECHO_SLOT_EXPECT="r-old")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("another reservation", r.stderr)
        self.assertTrue(holder.exists())
        r = self.script("slots", "after-pr", cwd=self.slots / "1", ECHO_SLOT_EXPECT=new_id)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(holder.exists())

    @tags("disk-mid")
    def test_a_reserved_hook_may_write_the_slot(self):
        """The reservation trigger runs outside the guard; its `set` takes the guard itself, no deadlock."""
        r = subprocess.run([sys.executable, "_echo/echo.py", "area", "add", "billing", "Billing."], cwd=self.repo,
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        (self.repo / "_echo/scripts/hookset.py").write_text(
            "import os, subprocess, sys\n"
            "subprocess.run([sys.executable, '_echo/echo.py', 'set', 'billing', 'Hook text. X.', '--tag', 'code'],\n"
            "               cwd=os.getcwd(), check=True)\n", encoding="utf-8")
        r = subprocess.run([sys.executable, "_echo/echo.py", "trigger", "add", "echo:slot-reserved",
                            "scripts/hookset.py"], cwd=self.repo, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "--no-verify", "-m", "hook set")
        git(self.repo, "push", "-q", "origin", "main")
        self.assertEqual(self.slots_cmd("init").returncode, 0)
        r = self.slots_cmd("reserve", "t1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.slots / "1/_echo/knowledge/billing/code.md").exists())

    def test_verify(self):
        def verify(body: str, head: str = "task/t1") -> subprocess.CompletedProcess:
            return self.pr_cmd("verify", "7", FAKE_GH_VIEW=json.dumps({"body": body, "headRefName": head}))

        r = verify("Adds it.\n\n<!-- echo-pr: branch=task/t1 -->")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "PR 7: opened by `pr open` (branch task/t1)"))
        r = verify("Opened by hand.")
        self.assertEqual(r.returncode, 1)
        self.assertIn("PR 7 was not opened by `pr open` (no mark): do not merge", r.stderr)
        r = verify("<!-- echo-pr: branch=task/t1 -->", head="task/other")
        self.assertIn("mark is for task/t1, the PR is from task/other", r.stderr)


if __name__ == "__main__":
    unittest.main()
