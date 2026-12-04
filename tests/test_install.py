import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from echo_lib.errors import EchoError
from echo_lib.install import install
from tests.helpers import make_git_dir

SOURCE = Path(__file__).resolve().parent.parent


class InstallTests(unittest.TestCase):
    def test_install_fresh_and_idempotent(self):
        repo = make_git_dir(self)
        install(SOURCE, repo)
        for p in ["_echo/echo.py", "_echo/echo_lib/base.py", "_echo/areas.txt", "_echo/tags.txt", "_echo/hints",
                  "_echo/knowledge", "_echo/history.jsonl",
                  ".claude/skills/echo/SKILL.md", ".claude/skills/echo-hints/SKILL.md"]:
            self.assertTrue((repo / p).exists(), p)
        (repo / "_echo/areas.txt").write_text("server\n", encoding="utf-8")
        install(SOURCE, repo)
        self.assertEqual((repo / "_echo/areas.txt").read_text(encoding="utf-8"), "server\n")
        self.assertEqual((repo / ".gitignore").read_text(encoding="utf-8").count("_echo/base.json"), 1)
        self.assertFalse((repo / "_echo/tests").exists())
        self.assertFalse(any((repo / "_echo").rglob("__pycache__")))
        self.assertEqual((repo / "_echo/.gitignore").read_text(encoding="utf-8"), "__pycache__/\n")
        self.assertEqual((repo / "_echo/.gitattributes").read_text(encoding="utf-8"), "hits.jsonl merge=union\n")

    def test_installed_cli_runs(self):
        repo = make_git_dir(self)
        install(SOURCE, repo)
        r = subprocess.run([sys.executable, str(repo / "_echo/echo.py"), "--root", str(repo), "build"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_install_not_git_fails(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with self.assertRaises(EchoError):
            install(SOURCE, Path(tmp.name))


if __name__ == "__main__":
    unittest.main()
