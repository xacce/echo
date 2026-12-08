import json
import subprocess
import sys
import unittest
from pathlib import Path

from echo_lib import index
from echo_lib.errors import EchoError
from echo_lib.install import install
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
    def setUp(self):
        self.repo = make_git_dir(self)
        for name, text in TEAM.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text, encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "team")

    def install_and_commit(self, bundles=("core",)):
        install(SOURCE, self.repo, list(bundles), private=True, slots=2)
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
                         {"mode": "private", "slots": 2})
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

    def test_slot_count_from_config(self):
        self.install_and_commit(["slots"])
        r = echo(self.repo, "run", "slots", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("slot 2", r.stdout)
        self.assertNotIn("slot 3", r.stdout)

    def test_hooks_path_inside_repo_gets_no_stubs(self):
        hooks = self.repo / ".githooks"
        hooks.mkdir()
        (hooks / "README").write_text("team hooks\n", encoding="utf-8")
        git(self.repo, "config", "core.hooksPath", ".githooks")
        with self.assertRaises(EchoError) as e:
            install(SOURCE, self.repo, ["core"], private=True)
        self.assertIn("inside the repo", str(e.exception))
        self.assertEqual(sorted(p.name for p in hooks.iterdir()), ["README"])


if __name__ == "__main__":
    unittest.main()
