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

FAKE_GH = """import json, os, sys
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if os.environ.get("FAKE_GH_FAIL"):
    print("gh: no permission", file=sys.stderr); sys.exit(1)
if sys.argv[1:3] == ["pr", "view"]:
    if "FAKE_GH_VIEW" not in os.environ:
        print("no pull requests found", file=sys.stderr); sys.exit(1)
    print(os.environ["FAKE_GH_VIEW"])
else:
    print("https://example.test/pr/1")
"""


def out(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


class SlotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.origin = self.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
            git(self.repo, "config", k, v)
        install(SOURCE, self.repo, ["slots"])
        with (self.repo / "CLAUDE.md").open("a", encoding="utf-8") as f:
            f.write("echo-slots: 2\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "echo")
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "push", "-q", "-u", "origin", "main")
        git(self.repo, "remote", "set-head", "origin", "main")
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
        self.assertIn("PR not created: gh: no permission", r.stderr)
        self.assertIn("slot 1: reserved", self.slots_cmd("status").stdout)
        (slot1 / "dirty.txt").write_text("x\n", encoding="utf-8")
        self.assertEqual(self.slots_cmd("release", "--force", cwd=slot1).returncode, 0)
        self.assertFalse((slot1 / "dirty.txt").exists())

    def test_main_checkout_commits_pass_and_count_default(self):
        self.assertEqual(self.commit(self.repo, "direct.txt").returncode, 0)
        (self.repo / "CLAUDE.md").write_text("Before any task, read `_echo/index.md` and follow it.\n", encoding="utf-8")
        self.assertEqual(len(self.slots_cmd("status").stdout.splitlines()), 3)
        r = self.pr_cmd("open", "--title", "T")
        self.assertIn("not on a task branch (on main)", r.stderr)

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
