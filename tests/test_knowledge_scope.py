"""What `prompt` serves an agent after task 212: no tests pipeline, and the lines an agent needs are there."""

import os
import subprocess
import sys
import unittest
from pathlib import Path

from echo_lib import versions

SOURCE = Path(__file__).resolve().parent.parent


class PromptTests(unittest.TestCase):
    """The served text, through the real command: the pipeline's clauses are gone, short stable pieces stay."""

    def prompt(self, *args: str) -> str:
        env = {**os.environ, "ECHO_ROOT": str(SOURCE)}
        r = subprocess.run([sys.executable, str(SOURCE / "_echo/echo.py"), "--root", str(SOURCE), "prompt",
                            "--no-count", *args], capture_output=True, text=True, encoding="utf-8", env=env,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_the_tasks_plan_prompt_has_no_pipeline(self):
        text = self.prompt("--area", "tasks.plan")
        for gone in ("5 min total", "99 rounds", "picked run in 3 min", "mattflow pick", "budget_end",
                     "budget_pick", "budget_release", "budget_refresh", "tests-refresh", "make the tests faster",
                     "filler"):
            self.assertNotIn(gone, text, gone)
        for kept in ("test wishes", "agents !run tests: build + `run tests lint`"):
            self.assertIn(kept, text, kept)

    def test_the_tests_tag_prompt_has_no_pipeline(self):
        text = self.prompt("--tag", "tests")
        for gone in ("budget: run over", "actuality: 0..1", "merge: after merging", "filler: `run", "tests merged"):
            self.assertNotIn(gone, text, gone)
        for kept in ("speed: measured", "new test: put into existing group", "cleanup: test cleans up after itself"):
            self.assertIn(kept, text, kept)


class MigrationNoteTests(unittest.TestCase):
    """The note is a patch and names the upgrade, wherever the release has moved it by now."""

    def test_the_note(self):
        note = next(SOURCE.glob("migrations/*/task-212.md"), None)
        if note is None:
            self.skipTest("the note for task 212 is gone")
        bump, errs = versions.check_migration(note)
        self.assertEqual(errs, [])
        self.assertEqual(bump, "patch")
        self.assertIn("python _echo/echo.py bundle upgrade", note.read_text(encoding="utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
