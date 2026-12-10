"""`mattflow plan` alone: a plan file that is not valid JSON is a one-line error, and a valid one still plans.

Separate from tests/test_mattflow.py, whose end-to-end chains are minutes of work: these two checks need one
install and a single in-process call, so a task that changes them is not held up by that whole file.
"""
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


class MattFlowPlanJsonTests(unittest.TestCase):
    """A refused plan says why on one line and makes nothing; a valid plan still makes its task."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        cls.repo = Path(tmp.name).resolve()
        git(cls.repo, "init", "-q", "-b", "main")
        install(SOURCE, cls.repo, ["matt-flow"])
        (cls.repo / "_echo/config.json").write_text(json.dumps({"tiers": {
            t: {"agent": "claude", "model": "m-" + t} for t in ("junior", "middle", "senior")}}), encoding="utf-8")

    def plan_calls(self, plan: dict | None, raw: str | None = None) -> tuple[int, str, list]:
        """`mattflow.plan` with `tasks` replaced by a recorder (no task is made): (exit code, stderr, the calls).
        `raw` is the plan file's text as it is (for a file that is not JSON); else `plan` is written as JSON."""
        (self.repo / "plan.json").write_text(raw if raw is not None else json.dumps(plan), encoding="utf-8")
        code = "\n".join([
            "import json, sys",
            "sys.path.insert(0, '_echo/scripts')",
            "import mattflow",
            "calls = []",
            "def tasks(*a):",
            "    calls.append(list(a))",
            "    return {'id': len(calls)}",
            "mattflow.tasks = tasks",
            "try:",
            "    mattflow.plan(mattflow.Path('plan.json'))",
            "except mattflow.FlowError as e:",
            "    print(e, file=sys.stderr)",
            "    sys.exit(1)",
            "print(json.dumps(calls))"])
        env = {k: v for k, v in os.environ.items() if k not in ("ECHO_ROOT", "ECHO_TASK_SCOPE")}
        r = subprocess.run([sys.executable, "-c", code], cwd=self.repo, capture_output=True, text=True, timeout=120,
                           env=env)
        return r.returncode, r.stderr, json.loads(r.stdout) if r.returncode == 0 else []

    def test_a_plan_that_is_not_json_is_a_one_line_error(self):
        code, err, calls = self.plan_calls(None, raw='{"name": "p",\n  "unit": }')
        self.assertEqual(code, 1, err)
        lines = err.strip().splitlines()
        self.assertEqual(len(lines), 1, err)  # no traceback
        self.assertIn("plan file is not valid JSON: plan.json: line 2, column 11", lines[0])
        self.assertEqual(calls, [])  # refused before any task is made

    def test_a_valid_plan_still_plans(self):
        code, err, calls = self.plan_calls({"name": "p", "unit": "u", "tasks": [
            {"key": "a", "title": "A", "tier": "junior", "body": "x"}]})
        self.assertEqual(code, 0, err)
        self.assertEqual([c[1] for c in calls if c[0] == "add"],
                         ["A", "Tests: A", "Owner check: A", "Finish: p", "Merge into dev: p"])  # it still plans


if __name__ == "__main__":
    unittest.main()
