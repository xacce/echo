import json
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

from catalog_lib import index
from echo_lib import triggers
from echo_lib.install import install
from echo_lib.project import Project
from tests.helpers import git, make_git_dir

SOURCE = Path(__file__).resolve().parent.parent
TEAM = {"CLAUDE.md": "team rules\n", "AGENTS.md": "team agents\n", "game/CLAUDE.md": "nested rules\n"}


def echo(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "_echo/echo.py"), *args], cwd=root, capture_output=True,
                          text=True)


def status(root: Path) -> str:
    return subprocess.run(["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True,
                          check=True).stdout


class PrivateModeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):  # the team's repo is the same for every test: made once, copied into each test's folder
        cls.template = types.SimpleNamespace(addCleanup=cls.addClassCleanup)
        repo = make_git_dir(cls.template)
        for name, text in TEAM.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "team")
        cls.team = repo

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        shutil.copytree(self.team, self.repo)

    def install_and_commit(self, bundles=("core", "catalog")):
        install(SOURCE, self.repo, list(bundles), private=True)
        git(self.repo, "add", "-A")
        r = subprocess.run(["git", "-C", str(self.repo), "commit", "-q", "-m", "echo"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # the core check passes with the team's nested CLAUDE.md

    def assert_team_files_untouched(self, root: Path):
        for name, text in TEAM.items():
            self.assertEqual((root / name).read_text(encoding="utf-8"), text, name)

    def test_install_keeps_team_files_and_local_files_out_of_git(self):
        self.install_and_commit()
        self.assert_team_files_untouched(self.repo)
        self.assertIn(index.LINK, (self.repo / "CLAUDE.local.md").read_text(encoding="utf-8"))
        self.assertTrue((self.repo / ".claude/skills/echo/SKILL.md").exists())
        self.assertTrue((self.repo / ".claude/skills/echo-hints/SKILL.md").exists())
        self.assertEqual(json.loads((self.repo / "_echo/config.json").read_text(encoding="utf-8")),
                         {"mode": "private"})
        self.assertFalse((self.repo / ".gitignore").exists())  # ignored through .git/info/exclude
        self.assertIn("/CLAUDE.local.md", (self.repo / ".git/info/exclude").read_text(encoding="utf-8"))
        self.assertIn("* linguist-generated=true", (self.repo / "_echo/.gitattributes").read_text(encoding="utf-8"))
        self.assertEqual(status(self.repo), "")
        tracked = subprocess.run(["git", "-C", str(self.repo), "ls-files"], capture_output=True, text=True).stdout
        self.assertIn("_echo/claude-skills/echo/SKILL.md", tracked)
        self.assertNotIn("CLAUDE.local.md", tracked)
        self.assertNotIn(".claude/skills/", tracked)

    def test_commands_never_touch_team_files(self):
        self.install_and_commit()
        for args in (["area", "add", "server", "Server code."], ["tag", "add", "docs", "Task changes docs."],
                     ["index"], ["prompt", "--tag", "code"], ["hint", "add", "--tag", "code", "x"]):
            r = echo(self.repo, *args)
            self.assertEqual(r.returncode, 0, f"{args}: {r.stderr}")
        self.assert_team_files_untouched(self.repo)
        r = echo(self.repo, "migrate")
        self.assertNotIn("game/CLAUDE.md", r.stdout)
        install(SOURCE, self.repo)  # a reinstall without --private stays private
        self.assertTrue(json.loads((self.repo / "_echo/config.json").read_text(encoding="utf-8"))["mode"] == "private")
        self.assert_team_files_untouched(self.repo)

    def test_new_worktree_gets_local_files_on_checkout(self):
        self.install_and_commit()
        wt = self.repo.parent / f"{self.repo.name}-wt"
        git(self.repo, "worktree", "add", "-q", str(wt))
        self.addCleanup(git, self.repo, "worktree", "remove", "--force", str(wt))
        self.assertIn(index.LINK, (wt / "CLAUDE.local.md").read_text(encoding="utf-8"))
        self.assertTrue((wt / ".claude/skills/echo/SKILL.md").exists())
        self.assertEqual(status(wt), "")
        self.assert_team_files_untouched(wt)

        (wt / "CLAUDE.local.md").unlink()
        r = echo(wt, "local")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("wrote CLAUDE.local.md", r.stdout)
        self.assertEqual(echo(wt, "local").stdout, "")  # nothing missing

        git(wt, "checkout", "-q", "HEAD~1")  # a commit without echo: the local files stay ignored
        self.assertEqual(status(wt), "")
        (wt / "CLAUDE.local.md").unlink()
        self.assertEqual(index.problems(Project(self.repo)), [])  # no check on the uncommitted CLAUDE.local.md

    def test_failing_post_checkout_does_not_fail_checkout(self):
        self.install_and_commit()
        (self.repo / "_echo/scripts").mkdir(exist_ok=True)
        (self.repo / "_echo/scripts/fail.py").write_text("import sys\nsys.exit('boom')\n", encoding="utf-8")
        self.assertEqual(echo(self.repo, "trigger", "add", "git:post-checkout", "scripts/fail.py").returncode, 0)
        r = subprocess.run(["git", "-C", str(self.repo), "checkout", "-q", "-b", "x"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("failed (ignored)", r.stderr)

    def test_shared_install_turns_private(self):
        (self.repo / "CLAUDE.md").write_text("team rules\n", encoding="utf-8")
        install(SOURCE, self.repo, ["core", "catalog"])
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "--no-verify", "-m", "shared echo")
        self.assertIn(index.LINK, (self.repo / "CLAUDE.md").read_text(encoding="utf-8"))
        out = install(SOURCE, self.repo, private=True)
        self.assertIn("removed the echo link from CLAUDE.md", out)
        self.assertIn("untracked .claude/skills/echo", out)
        self.install_and_commit()
        self.assert_team_files_untouched(self.repo)
        tracked = subprocess.run(["git", "-C", str(self.repo), "ls-files"], capture_output=True, text=True).stdout
        self.assertNotIn(".claude/skills/", tracked)
        self.assertTrue((self.repo / ".claude/skills/echo/SKILL.md").exists())
        self.assertEqual(status(self.repo), "")

    def test_agents_only_repo_keeps_agents_md_for_claude(self):
        (self.repo / "CLAUDE.md").unlink()
        install(SOURCE, self.repo, ["catalog"], private=True)
        self.assertEqual((self.repo / "CLAUDE.local.md").read_text(encoding="utf-8").splitlines(),
                         ["@AGENTS.md", index.LINK])

    def test_slot_count_from_config(self):
        self.install_and_commit(["slots"])
        self.assertEqual(echo(self.repo, "run", "slots", "count", "2").returncode, 0)
        self.assertEqual(json.loads((self.repo / "_echo/config.json").read_text(encoding="utf-8"))["slots"], 2)
        r = echo(self.repo, "run", "slots", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("slot 2", r.stdout)
        self.assertNotIn("slot 3", r.stdout)

    def test_shared_install_leaves_team_hooks_path_alone(self):
        hooks = self.repo / ".githooks"
        hooks.mkdir()
        (hooks / "post-merge").write_text("#!/bin/sh\necho team\n", encoding="utf-8", newline="\n")
        git(self.repo, "add", ".githooks")
        git(self.repo, "commit", "-q", "--no-verify", "-m", "team hooks")
        git(self.repo, "config", "core.hooksPath", ".githooks")
        install(SOURCE, self.repo)  # shared, no git: binding: echo's own hooks stay out of the team's
        self.assertEqual(sorted(p.name for p in hooks.iterdir()), ["post-merge"])
        self.assertEqual((hooks / "post-merge").read_text(encoding="utf-8"), "#!/bin/sh\necho team\n")
        self.assertEqual(triggers.missing_hooks(Project(self.repo)), [])  # and prompt does not ask for them

    def test_team_hooks_path_gets_no_stubs(self):
        hooks = self.repo / ".githooks"
        hooks.mkdir()
        (hooks / "README").write_text("team hooks\n", encoding="utf-8")
        git(self.repo, "config", "core.hooksPath", ".githooks")
        out = install(SOURCE, self.repo, ["core"], private=True)
        self.assertTrue(any("holds the team's hooks" in l for l in out), out)
        self.assertIn("git:post-checkout echo.py local", (self.repo / "_echo/triggers.txt").read_text(encoding="utf-8"))
        self.assertTrue((self.repo / "_echo/bundles.json").exists())  # the install went on
        self.assertEqual(sorted(p.name for p in hooks.iterdir()), ["README"])  # not even echo's post-merge
        self.assertEqual(triggers.install_hooks(Project(self.repo)), [])

    def test_absolute_team_hooks_path_from_worktree_gets_no_stubs(self):
        self.install_and_commit()
        wt = self.repo.parent / f"{self.repo.name}-wt"
        git(self.repo, "worktree", "add", "-q", str(wt))
        self.addCleanup(git, self.repo, "worktree", "remove", "--force", str(wt))
        hooks = self.repo / ".githooks"
        hooks.mkdir()
        (hooks / "README").write_text("team hooks\n", encoding="utf-8")
        git(self.repo, "config", "core.hooksPath", hooks.as_posix())
        self.assertEqual(echo(wt, "trigger", "install").returncode, 0)
        self.assertEqual(sorted(p.name for p in hooks.iterdir()), ["README"])


if __name__ == "__main__":
    unittest.main()
