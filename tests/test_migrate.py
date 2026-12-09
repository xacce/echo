import subprocess
import sys
import unittest
from pathlib import Path

from catalog_lib import migrate
from catalog_lib.changes import tag_add
from echo_lib.project import Project
from tests.helpers import git, install_catalog, make_repo, tags

ECHO = Path(__file__).resolve().parent.parent / "echo.py"


class MigrateTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self)
        self.proj = Project(self.root)

    def put(self, rel: str, text="rules\n") -> None:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    @tags("fast")
    def test_nested_agent_files(self):
        self.put("CLAUDE.md")
        self.put("server/CLAUDE.md")
        self.put("client/ui/AGENTS.md")
        self.put("vendor/CLAUDE.md")
        self.put("build/CLAUDE.md")
        self.put(".gitignore", "build/\n")
        self.put("_echo/migrate-ignore.txt", "# keep vendor docs\nvendor/*\n")
        sub = self.root / "sub"
        sub.mkdir()
        git(sub, "init", "-q")
        (sub / "CLAUDE.md").write_text("x\n", encoding="utf-8")
        self.assertEqual(migrate.nested_agent_files(self.proj), ["client/ui/AGENTS.md", "server/CLAUDE.md"])

    @tags("slow")
    def test_report_and_catalog_problems(self):
        install_catalog(self.root)
        tag_add(self.proj, "code", "Task writes code.")
        self.assertEqual(migrate.report(self.proj), [])
        self.put("server/CLAUDE.md")
        lines = migrate.report(self.proj)
        self.assertIn("    server/CLAUDE.md", lines)
        self.assertTrue(any("candidates by folder: server" in l for l in lines))
        self.assertEqual(len(migrate.catalog_problems(self.proj)), 1)
        r = subprocess.run([sys.executable, str(ECHO), "--root", str(self.root), "migrate"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        (self.root / "server/CLAUDE.md").unlink()
        (self.root / "AGENTS.md").write_text("mine\n", encoding="utf-8")
        self.assertEqual(migrate.catalog_problems(self.proj), ["AGENTS.md: no link to the echo index: run `python _echo/echo.py index`"])
        r = subprocess.run([sys.executable, str(ECHO), "--root", str(self.root), "index"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = subprocess.run([sys.executable, str(ECHO), "--root", str(self.root), "migrate"], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout), (0, "nothing to migrate\n"))


if __name__ == "__main__":
    unittest.main()
