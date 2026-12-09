import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from echo_lib.errors import EchoError
from echo_lib.install import install
from tests.helpers import make_git_dir, tags

SOURCE = Path(__file__).resolve().parent.parent


class InstallTests(unittest.TestCase):
    @tags("slow")
    def test_install_fresh_and_idempotent(self):
        repo = make_git_dir(self)
        install(SOURCE, repo)
        for p in ["_echo/echo.py", "_echo/echo_lib/bundles.py"]:
            self.assertTrue((repo / p).exists(), p)
        for p in ["_echo/index.md", "_echo/areas.txt", "_echo/knowledge", "CLAUDE.md", "AGENTS.md", ".claude"]:
            self.assertFalse((repo / p).exists(), p)  # no catalog: none of it; no old shared files
        (repo / "_echo/areas").mkdir()
        (repo / "_echo/areas/server.json").write_text('{"description": "S."}\n', encoding="utf-8")
        install(SOURCE, repo)
        self.assertEqual((repo / "_echo/areas/server.json").read_text(encoding="utf-8"), '{"description": "S."}\n')
        self.assertEqual((repo / ".gitignore").read_text(encoding="utf-8").count("_echo/base.json"), 1)
        self.assertFalse((repo / "_echo/tests").exists())
        self.assertFalse(any((repo / "_echo").rglob("__pycache__")))
        self.assertEqual((repo / "_echo/.gitignore").read_text(encoding="utf-8"), "__pycache__/\n")
        self.assertFalse((repo / "_echo/.gitattributes").exists())  # nothing needs a merge driver
        install(SOURCE, repo, ["catalog"])
        for p in ["_echo/scripts/catalog.py", "CLAUDE.md", "AGENTS.md",
                  ".claude/skills/echo/SKILL.md", ".claude/skills/echo-hints/SKILL.md"]:
            self.assertTrue((repo / p).exists(), p)

    @tags("slow")
    def test_installed_cli_runs(self):
        repo = make_git_dir(self)
        install(SOURCE, repo)
        r = subprocess.run([sys.executable, str(repo / "_echo/echo.py"), "--root", str(repo), "build"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("bundle install catalog", r.stderr)
        install(SOURCE, repo, ["catalog"])
        r = subprocess.run([sys.executable, str(repo / "_echo/echo.py"), "--root", str(repo), "build"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    @tags("fast")
    def test_install_not_git_fails(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with self.assertRaises(EchoError):
            install(SOURCE, Path(tmp.name))


if __name__ == "__main__":
    unittest.main()
