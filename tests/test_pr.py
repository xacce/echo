import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from echo_lib.install import install
from tests.helpers import git
from tests.test_slots import FAKE_GH, out

SOURCE = Path(__file__).resolve().parent.parent

NEEDS_NOTE = """import os, subprocess, sys
files = subprocess.run(["git", "diff", "--name-only", os.environ["ECHO_PR_BASE"] + "...HEAD"],
                       capture_output=True, text=True).stdout.split()
if "NOTE.md" not in files:
    print("add NOTE.md"); sys.exit(1)
"""
LOG_URL = """import os
with open(os.environ["POST_LOG"], "w") as f:
    f.write(os.environ["ECHO_PR_BRANCH"] + " " + os.environ["ECHO_PR_URL"])
"""


class PrTests(unittest.TestCase):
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
        self.log = self.tmp / "gh.log"
        self.post = self.tmp / "post.log"
        install(SOURCE, self.repo, ["pr"])
        (self.repo / "_echo/checks/needs_note.py").write_text(NEEDS_NOTE, encoding="utf-8")
        (self.repo / "_echo/checks/log_url.py").write_text(LOG_URL, encoding="utf-8")
        self.echo("trigger", "add", "echo:pre-pr", "checks/needs_note.py")
        self.echo("trigger", "add", "echo:post-pr", "checks/log_url.py")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "echo")
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "push", "-q", "-u", "origin", "main")
        git(self.repo, "remote", "set-head", "origin", "main")
        (self.tmp / "fake_gh.py").write_text(FAKE_GH, encoding="utf-8")

    def echo_at(self, cwd: Path, *args: str, **env) -> subprocess.CompletedProcess:
        e = {**os.environ, "ECHO_GH": str(self.tmp / "fake_gh.py"), "FAKE_GH_LOG": str(self.log),
             "POST_LOG": str(self.post), **env}
        return subprocess.run([sys.executable, str(cwd / "_echo/echo.py"), *args], cwd=cwd,
                              capture_output=True, text=True, env=e)

    def echo(self, *args: str, **env) -> subprocess.CompletedProcess:
        return self.echo_at(self.repo, *args, **env)

    def commit(self, name: str) -> None:
        (self.repo / name).write_text("x\n", encoding="utf-8")
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)

    def test_start_checks_open(self):
        r = self.echo("run", "pr", "start", "t1")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "branch task/t1 from origin/main"), r.stderr)
        self.commit("feature.txt")
        r = subprocess.run(["git", "-C", str(self.repo), "push", "-q", "origin", "task/t1"], capture_output=True, text=True)
        self.assertIn("push of task/t1 only through", r.stdout + r.stderr)

        r = self.echo("run", "pr", "open", "--title", "F")
        self.assertEqual(r.returncode, 1)
        self.assertIn("PR not opened. Do what the checks say", r.stderr)
        self.assertIn("checks/needs_note.py: add NOTE.md", r.stderr)
        self.assertNotIn("task/t1", out(self.origin, "ls-remote", "--heads", "."))
        self.assertFalse(self.log.exists())

        self.commit("NOTE.md")
        r = self.echo("run", "pr", "open", "--title", "F", "--body", "B")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("refs/heads/task/t1", out(self.origin, "ls-remote", "--heads", "."))
        calls = [json.loads(l) for l in self.log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(calls[-1][:2], ["pr", "create"])
        self.assertEqual(calls[-1][calls[-1].index("--base") + 1], "main")  # no branches setting: as before
        self.assertEqual(self.post.read_text(), "task/t1 https://example.test/pr/1")

        self.commit("more.txt")
        r = self.echo("run", "pr", "open", "--title", "F",
                      FAKE_GH_VIEW=json.dumps({"url": "https://example.test/pr/1", "state": "OPEN"}))
        self.assertEqual(r.stdout.strip(), "pushed to the open PR https://example.test/pr/1", r.stderr)
        self.assertEqual(len(self.log.read_text(encoding="utf-8").splitlines()), len(calls) + 1)  # only a view

    def gh_user(self, name: str) -> None:
        (self.repo / "_echo/config.json").write_text(json.dumps({"pr": {"gh_user": name}}), encoding="utf-8")

    def test_gh_user_from_the_main_checkout(self):
        self.gh_user("owner")  # not committed: a worktree does not have it
        wt = self.tmp / "wt"
        git(self.repo, "worktree", "add", "-q", "-b", "task/w", str(wt), "origin/main")
        (wt / "NOTE.md").write_text("x\n", encoding="utf-8")
        git(wt, "add", "NOTE.md")
        git(wt, "commit", "-q", "-m", "note")
        tokens = self.tmp / "tokens.log"
        e = {**os.environ, "ECHO_GH": str(self.tmp / "fake_gh.py"), "FAKE_GH_LOG": str(self.log),
             "POST_LOG": str(self.post), "FAKE_GH_USERS": "me,owner", "FAKE_GH_TOKENS": str(tokens)}
        r = subprocess.run([sys.executable, str(wt / "_echo/echo.py"), "run", "pr", "open", "--title", "F"], cwd=wt,
                           capture_output=True, text=True, env=e)
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = [json.loads(l) for l in tokens.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([c[0] for c in calls], [["auth", "token"], ["pr", "view"], ["pr", "create"]])
        self.assertEqual([c[1] for c in calls[1:]], ["tok-owner", "tok-owner"])

    def test_gh_user_not_logged_in_stops_before_the_push(self):
        self.gh_user("owner")
        self.echo("run", "pr", "start", "t1")
        self.commit("NOTE.md")
        r = self.echo("run", "pr", "open", "--title", "F", FAKE_GH_USERS="me")
        self.assertEqual(r.returncode, 1)
        self.assertIn("gh: account owner (pr.gh_user in _echo/config.json) is not logged in", r.stderr)
        self.assertNotIn("task/t1", out(self.origin, "ls-remote", "--heads", "."))

    def test_gh_failing_to_read_the_pr_is_not_no_pr(self):
        self.echo("run", "pr", "start", "t1")
        self.commit("NOTE.md")
        r = self.echo("run", "pr", "open", "--title", "F", FAKE_GH_VIEW_FAIL="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("gh cannot read the PR of task/t1: GraphQL: Could not resolve to a Repository", r.stderr)
        calls = [json.loads(l) for l in self.log.read_text(encoding="utf-8").splitlines()]
        self.assertNotIn(["pr", "create"], [c[:2] for c in calls])

    def test_open_refuses_on_main_and_without_commits(self):
        self.assertIn("not on a task branch (on main)", self.echo("run", "pr", "open", "--title", "F").stderr)
        self.echo("run", "pr", "start", "t1")
        self.assertIn("no commits on task/t1 since origin/main", self.echo("run", "pr", "open", "--title", "F").stderr)
        self.assertIn("bad task name", self.echo("run", "pr", "start", "a b").stderr)

    def make_dev(self) -> None:
        (self.repo / "_echo/config.json").write_text(
            json.dumps({"branches": {"dev": "develop", "staging": "no-such-staging"}}), encoding="utf-8")
        git(self.repo, "push", "-q", "origin", "main:refs/heads/develop")

    def push(self, branch: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(self.repo), "push", "-q", "origin", branch], capture_output=True,
                              text=True)

    def test_start_and_open_use_the_dev_branch(self):
        self.make_dev()
        self.commit("on-main.txt")  # main moves on: a branch from dev must not carry it
        r = self.echo("run", "pr", "start", "t1")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "branch task/t1 from origin/develop"), r.stderr)
        self.assertFalse((self.repo / "on-main.txt").exists())
        self.commit("NOTE.md")
        r = self.echo("run", "pr", "open", "--title", "F")
        self.assertEqual(r.returncode, 0, r.stderr)
        create = json.loads(self.log.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(create[create.index("--base") + 1], "develop")

    def test_an_explicit_base_wins_over_dev(self):
        self.make_dev()
        self.echo("run", "pr", "start", "t1")
        self.commit("NOTE.md")
        r = self.echo("run", "pr", "open", "--title", "F", "--base", "main")
        self.assertEqual(r.returncode, 0, r.stderr)
        create = json.loads(self.log.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(create[create.index("--base") + 1], "main")

    def test_branches_come_from_the_main_checkout(self):
        subprocess.run(["git", "-C", str(self.repo), "push", "-q", "origin", "main:refs/heads/develop"], check=True,
                       env={**os.environ, "ECHO_PR_PUSH": "1"})
        (self.repo / "_echo/config.json").write_text(json.dumps({"branches": {"dev": "develop"}}), encoding="utf-8")
        wt = self.tmp / "wt"
        git(self.repo, "worktree", "add", "-q", "-b", "task/w", str(wt), "origin/main")
        (wt / "NOTE.md").write_text("x\n", encoding="utf-8")
        git(wt, "add", "NOTE.md")
        git(wt, "commit", "-q", "-m", "note")
        r = self.echo_at(wt, "run", "pr", "open", "--title", "F")  # the worktree has no config of its own
        self.assertEqual(r.returncode, 0, r.stderr)
        create = json.loads(self.log.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(create[create.index("--base") + 1], "develop")

    def test_dev_is_fetched_in_a_single_branch_clone(self):
        subprocess.run(["git", "-C", str(self.repo), "push", "-q", "origin", "main:refs/heads/develop"], check=True,
                       env={**os.environ, "ECHO_PR_PUSH": "1"})
        narrow = self.tmp / "narrow"
        subprocess.run(["git", "clone", "-q", "--single-branch", "--branch", "main", str(self.origin), str(narrow)],
                       check=True)
        (narrow / "_echo/config.json").write_text(json.dumps({"branches": {"dev": "develop"}}), encoding="utf-8")
        r = self.echo_at(narrow, "run", "pr", "start", "t1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "branch task/t1 from origin/develop")

    def test_dev_may_be_pushed_but_staging_apart_from_main_may_not(self):
        self.make_dev()
        git(self.repo, "switch", "-q", "-c", "develop", "origin/develop")
        self.assertIn("not on a task branch (on develop)", self.echo("run", "pr", "open", "--title", "F").stderr)
        self.commit("d.txt")
        r = self.push("develop")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        git(self.repo, "switch", "-q", "-c", "no-such-staging")
        r = self.push("no-such-staging")
        self.assertIn("push of no-such-staging only through", r.stdout + r.stderr)

    def test_a_pr_is_refused_from_the_staging_branch(self):
        (self.repo / "_echo/config.json").write_text(
            json.dumps({"branches": {"dev": "develop", "staging": "release/next"}}), encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "push", "-q", "origin", "main:refs/heads/release/next"],
                       check=True, env={**os.environ, "ECHO_PR_PUSH": "1"})
        git(self.repo, "switch", "-q", "-c", "release/next", "origin/release/next")
        r = self.echo("run", "pr", "open", "--title", "F")
        self.assertIn("not on a task branch (on release/next)", r.stderr)

    def test_a_broken_branches_setting_never_blocks_a_push_to_main(self):
        (self.repo / "_echo/config.json").write_text('{"branches": {"dev": "-x"}}', encoding="utf-8")
        self.commit("m.txt")
        r = self.push("main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_core_the_guard_cannot_read_lets_every_push_through(self):
        gitinfo = self.repo / "_echo/echo_lib/gitinfo.py"  # a half-upgraded project: the core lacks main_branch
        gitinfo.write_text(gitinfo.read_text(encoding="utf-8").replace("def main_branch(", "def was_main_branch("),
                           encoding="utf-8")
        self.commit("m.txt")
        r = self.push("main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        git(self.repo, "switch", "-q", "-c", "task/free")
        self.commit("f.txt")
        r = self.push("task/free")  # nothing is guarded when the guard cannot tell what main is
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_missing_dev_branch_says_how_to_create_it(self):
        (self.repo / "_echo/config.json").write_text('{"branches": {"dev": "develop"}}', encoding="utf-8")
        r = self.echo("run", "pr", "start", "t1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the dev branch 'develop' (`branches.dev` in _echo/config.json) is not on origin: "
                      "`git fetch origin && git push origin origin/main:refs/heads/develop` creates it", r.stderr)

    def test_staging_is_read_but_does_not_move_work(self):
        (self.repo / "_echo/config.json").write_text('{"branches": {"staging": "release/next"}}', encoding="utf-8")
        r = self.echo("run", "pr", "start", "t1")  # dev is not set: the main branch, as before
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "branch task/t1 from origin/main"), r.stderr)
        self.commit("NOTE.md")
        r = self.echo("run", "pr", "open", "--title", "F")
        self.assertEqual(r.returncode, 0, r.stderr)
        create = json.loads(self.log.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(create[create.index("--base") + 1], "main")


if __name__ == "__main__":
    unittest.main()
