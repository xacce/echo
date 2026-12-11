import os
import subprocess
import sys
import unittest
from pathlib import Path

from tests.helpers import make_repo

GUARD = Path(__file__).resolve().parent.parent / "bundles" / "catalog" / "files" / "checks" / "catalog_knowledge_guard.py"
AGENT_ENV = ("ECHO_TASK_SCOPE", "CLAUDECODE", "AI_AGENT", "CODEX_SANDBOX", "OPENCODE")


class KnowledgeGuardTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self)
        self.write("_echo/knowledge/a.md", "a\n\nold\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

    def write(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")

    def guard(self, agent: bool) -> int:
        env = {k: v for k, v in os.environ.items() if k not in AGENT_ENV}
        if agent:
            env["CLAUDECODE"] = "1"
        return subprocess.run([sys.executable, str(GUARD)], cwd=self.root, env=env, capture_output=True).returncode

    def test_agent_change_refused_owner_passes(self):
        self.write("_echo/knowledge/a.md", "a\n\nnew\n")
        self.git("add", "-A")
        self.assertEqual(self.guard(agent=True), 1)
        self.assertEqual(self.guard(agent=False), 0)

    def test_agent_area_refused_hint_passes(self):
        self.write("_echo/areas/x.json", '{"description": ""}\n')
        self.git("add", "-A")
        self.assertEqual(self.guard(agent=True), 1)
        self.git("reset", "-q")
        self.write("_echo/hints/h.json", "{}\n")
        self.git("add", "_echo/hints")
        self.assertEqual(self.guard(agent=True), 0)

    def test_bundle_copy_passes(self):
        self.write("_echo/bundles/b/files/knowledge/b.md", "b\n\nx\n")
        self.write("_echo/knowledge/b.md", "b\n\nx\n")
        self.git("add", "-A")
        self.assertEqual(self.guard(agent=True), 0)


if __name__ == "__main__":
    unittest.main()
