"""file-limits: staged files on commit (as staged), every tracked file on `echo check`, settings, guidance."""
import json

from echo.testkit import TestCase


class FileLimitsTests(TestCase):
    def setUp(self):
        self.p = self.project(units=["file-limits"], local={
            "requires": {"file-limits": ">=1"}, "configure": {"file-limits": {"max_lines": 10}}})

    def put(self, path: str, lines: int, stage: bool = True) -> None:
        self.p.write(path, "x\n" * lines)
        if stage:
            self.p.git("add", path)

    def hook(self):
        return self.p.run("git-hook", "pre-commit")

    def test_only_staged_files_count_and_as_staged(self):
        self.put("old.cs", 20)
        self.p.git("commit", "-q", "-m", "old", "--no-verify")
        self.assertEqual(self.hook().returncode, 0)
        self.put("new.cs", 11)
        self.put("ok.cs", 10)
        self.put("data.json", 50)
        self.put("partly.cs", 5)
        self.p.write("partly.cs", "x\n" * 30)  # the worktree grew, the commit holds 5 lines
        r = self.hook()
        self.assertEqual(r.returncode, 2)
        facts = r.stderr.split("\n\n")[0]
        self.assertIn("file-limits:max-file-lines-commit: new.cs: 11 lines, limit 10", facts)
        self.assertNotIn("partly.cs", facts)
        self.assertNotIn("old.cs", facts)
        self.assertEqual(r.stderr.count("name the responsibilities"), 1)

    def test_check_counts_every_tracked_file_and_extensions_are_a_setting(self):
        self.put("old.cs", 20)
        self.put("data.json", 50)
        r = self.p.run("check")
        self.assertEqual(r.returncode, 2)
        self.assertIn("old.cs: 20 lines", r.stderr)
        self.assertNotIn("data.json", r.stderr)
        self.p.write("_echo/local/unit.json", json.dumps({"name": "local", "description": "t", "api": 1,
            "requires": {"file-limits": ">=1"},
            "configure": {"file-limits": {"max_lines": 40, "extensions": [".json"]}}}))
        r = self.p.run("check")
        self.assertIn("data.json: 50 lines, limit 40", r.stderr)
        self.assertNotIn("old.cs", r.stderr)

    def test_a_check_named_for_another_unit_skips_this_one(self):
        self.put("old.cs", 20)
        self.assertEqual(self.p.run("check", "core").returncode, 0)
        self.assertEqual(self.p.run("check", "file-limits").returncode, 2)
