"""tests' core:import: the journal, owners and perma red tests into its stores; its settings and ignore list."""
import json

from echo.testkit import TestCase


class Echo1Test(TestCase):
    def test_journal_owners_perma_and_settings_come_over(self):
        p = self.project(units=["tests"], local={"requires": {"tests": ">=1"}})
        v1 = p.echo1({"config.json": json.dumps({"tests": {"load_cap": 2, "limits": {"fast": 2}}}),
                      "tests/owners/50.json": '{"task": 50, "tests": ["python:a.B.c"]}',
                      "tests/owners/base.json": '{"tests": []}',
                      "tests/perma_red.json": '{"python:a.B.c": {"since": "x", "why": "flaky"}}',
                      "tests-ignore.txt": "# comment\n*.md\ndocs/*\n"})
        old = p.root / ".git" / "echo-tests"
        old.mkdir()
        (old / "runs.jsonl").write_text('{"id": 1}\n{"id": 2}\n', encoding="utf-8")
        (old / "groups.json").write_text("{}", encoding="utf-8")
        (old / "faster.lock").write_text("", encoding="utf-8")
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("journal: runs.jsonl, groups.json (2 runs)", r.stdout)
        self.assertNotIn("not carried", r.stdout)
        self.assertEqual(p.local_doc()["configure"]["tests"],
                         {"load_cap": 2, "limits": {"fast": 2}, "ignore": ["*.md", "docs/*"]})
        journal = p.root / ".git" / "echo" / "data" / "tests" / "journal"
        self.assertEqual((journal / "runs.jsonl").read_text(encoding="utf-8"), '{"id": 1}\n{"id": 2}\n')
        data = p.root / "_echo" / "data" / "tests"
        self.assertEqual(sorted(x.name for x in (data / "owners").glob("*.json")), ["50.json", "base.json"])
        self.assertIn("flaky", (data / "perma" / "red.json").read_text(encoding="utf-8"))

    def test_a_file_in_the_journal_echo_1_never_wrote_refuses(self):
        p = self.project(units=["tests"], local={"requires": {"tests": ">=1"}})
        v1 = p.echo1({})
        (p.root / ".git" / "echo-tests").mkdir()
        (p.root / ".git" / "echo-tests" / "mine.txt").write_text("?", encoding="utf-8")
        r = p.run("import", str(v1))
        self.assertIn("mine.txt: not echo 1's journal of tests", r.stderr)
