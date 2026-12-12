"""mattflow's help and its plan-file check: in-process, no install, no git, so each test is quick."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_mattflow import load_flow


class MattFlowHelpTests(unittest.TestCase):
    """`mattflow.main` for help and for a missing plan file: no task is made, no runner needed."""

    @classmethod
    def setUpClass(cls):
        cls.flow = load_flow()

    def capture(self, *argv) -> tuple[int, str, str]:
        """(exit code, stdout, stderr) of `main(argv)`; main reconfigures the streams, so they are wrappers."""
        streams = [io.BytesIO(), io.BytesIO()]
        wrappers = [io.TextIOWrapper(b, encoding="utf-8", newline="\n") for b in streams]  # no \r\n on Windows
        with mock.patch.object(sys, "stdout", wrappers[0]), mock.patch.object(sys, "stderr", wrappers[1]):
            code = self.flow.main(list(argv))
        for w in wrappers:
            w.flush()
        return code, streams[0].getvalue().decode("utf-8"), streams[1].getvalue().decode("utf-8")

    def test_help_flags_print_the_usage_and_exit_0(self):
        for flag in ("--help", "-h"):
            code, out, err = self.capture(flag)
            self.assertEqual((code, err), (0, ""), flag)
            self.assertIn("plan FILE.json", out)
            for name in self.flow.COMMANDS:  # every command is listed
                self.assertIn(name, out)

    def test_each_command_help_prints_its_own_usage(self):
        for name, (usage, what) in self.flow.COMMANDS.items():
            for flag in ("--help", "-h"):
                code, out, err = self.capture(name, flag)
                self.assertEqual((code, err), (0, ""), f"{name} {flag}")
                self.assertEqual(out, f"usage: mattflow.py {usage}\n\n{what}\n", f"{name} {flag}")

    def test_command_help_works_with_arguments_before_the_flag(self):
        code, out, err = self.capture("pick", "5", "1", "--help")  # would be a pick of tasks 5 and 1 without the flag
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(out.startswith("usage: mattflow.py pick TASK ID ..."), out)

    def test_missing_plan_file_is_a_one_line_error(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            missing = Path(tmp) / "missing.json"
            code, out, err = self.capture("plan", str(missing))
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, f"mattflow: plan file not found: {missing}\n")  # one line, no traceback

    def test_a_bad_plan_file_is_a_one_line_error(self):
        """Not JSON, valid JSON that is no object, or not UTF-8 at all: main names the file and exits 1; a
        traceback or a second line would mean the refusal is not handled."""
        cases = [('{"name": "p",\n  "unit": }', "is not valid JSON", "line 2, column 11"),
                 ("[]", "is not a JSON object", None), ("null", "is not a JSON object", None),
                 ('"x"', "is not a JSON object", None),
                 (b'{"name": "\xef\xf0\xe8"}', "is not UTF-8", "byte")]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            for i, (text, word, detail) in enumerate(cases):
                path = Path(tmp) / f"bad{i}.json"
                if isinstance(text, bytes):
                    path.write_bytes(text)
                else:
                    path.write_text(text, encoding="utf-8")
                code, out, err = self.capture("plan", str(path))
                self.assertEqual((code, out), (1, ""), path.name)
                self.assertEqual(len(err.splitlines()), 1, err)  # no traceback, nothing beside the line
                self.assertIn(word, err)
                self.assertIn(str(path), err)
                if detail:
                    self.assertIn(detail, err)

    def test_a_real_plan_file_still_plans(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            plan_file = Path(tmp) / "plan.json"
            plan_file.write_text(json.dumps({"name": "p", "unit": "u", "tasks": [
                {"key": "a", "title": "A", "tier": "middle", "body": "x"}]}), encoding="utf-8")
            calls = []

            def tasks(*args):  # the echo task system: recorded, not run
                calls.append(list(args))
                return {"id": len(calls)}

            with mock.patch.object(self.flow, "tasks", side_effect=tasks), \
                    mock.patch.object(self.flow, "load_tiers", return_value={}), \
                    mock.patch.object(self.flow, "root", return_value=Path(tmp)):
                made = self.flow.plan(plan_file)
        self.assertEqual(calls[0][:2], ["add", "A"])
        self.assertEqual(made["chain"], "chain/p")


if __name__ == "__main__":
    unittest.main()
