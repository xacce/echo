"""The matt-flow and tests knowledge tells an agent only what it does: the pipeline's budgets, rounds and test
gates are docs/design/, not the text an agent reads (task 212)."""

import unittest
from pathlib import Path

from echo_lib import versions

SOURCE = Path(__file__).resolve().parent.parent
MATT_FLOW = SOURCE / "bundles/matt-flow/files/knowledge/matt-flow.md"
TESTS = SOURCE / "bundles/tests/files/knowledge/tests.md"
NOTE = SOURCE / "migrations/unreleased/task-212.md"


def lines_of(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8-sig").splitlines()


class MattFlowKnowledgeTests(unittest.TestCase):
    """The chain's test pipeline is gone; what an agent does is still there."""

    def setUp(self):
        self.lines = lines_of(MATT_FLOW)
        self.text = "\n".join(self.lines)

    def test_the_pipeline_is_not_described(self):
        for gone in ("99 rounds", "mattflow pick", "budget_end", "budget_release", "budget_refresh",
                     "tests-refresh", "make the tests faster", "1800 s", "filler", "actuality"):
            self.assertNotIn(gone, self.text)

    def test_the_budgets_and_rounds_are_not_named(self):
        for gone in ("5 min", "10 min", "3 min", "budget:", "budget_pick", "too-slow runs", "rerun alone"):
            self.assertNotIn(gone, self.text)

    def test_an_agent_still_reads_what_it_does(self):
        self.assertIn("task: own slot + branch; test wishes; green -> PR -> chain branch; owner check merges",
                      self.lines)
        self.assertIn("agents !run tests: build + `run tests lint`; very-slow (measured) runs only as the task's "
                      "own tests", self.lines)


class TestsKnowledgeTests(unittest.TestCase):
    """A run's budget, actuality, the merge and the filler are the system's business, not the test writer's."""

    def setUp(self):
        self.starts = [line.split(":", 1)[0] for line in lines_of(TESTS)]

    def test_the_pipeline_lines_are_gone(self):
        for gone in ("budget", "actuality", "merge", "filler"):
            self.assertNotIn(gone, self.starts)

    def test_the_rules_for_writing_tests_stay(self):
        for kept in ("speed", "new test", "load", "exclusive", "staging", "group", "cleanup"):
            self.assertIn(kept, self.starts)


class MigrationNoteTests(unittest.TestCase):
    """The unreleased note is valid, a patch, and names both bundle versions it brings."""

    def test_the_note(self):
        bump, errs = versions.check_migration(NOTE)
        self.assertEqual(errs, [])
        self.assertEqual(bump, "patch")
        text = NOTE.read_text(encoding="utf-8-sig")
        self.assertIn("matt-flow 22", text)
        self.assertIn("tests 16", text)
        self.assertIn("python _echo/echo.py bundle upgrade", text)


if __name__ == "__main__":
    unittest.main()
