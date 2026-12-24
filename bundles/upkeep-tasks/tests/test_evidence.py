"""Validator evidence on real committed inputs. Each scripted attempt replaces a remote validator call."""
from unittest.mock import patch

from echo.testkit import TestCase, module


def finding(name, grade="B"):
    return {"validator": name, "path": "File.txt", "line": 1, "kind": "rule", "grade": grade, "why": "bad"}


def report(names, found, missed=()):
    return {"exit": 11 if missed else 10 if found else 0, "validators": names, "report": "report.md",
            "entries": [{"path": "File.txt", "ranges": None}], "coverage": {n: ["File.txt"] for n in names},
            "violations": found, "unchecked": [{"validator": n, "why": "offline"} for n in missed]}


class Evidence(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        self.p = self.project(units=["upkeep-tasks"], files={"File.txt": "original\n"})
        self.api = self.p.api("upkeep-tasks")
        self.unit = module("upkeep-tasks.upkeep")
        self.checks = self.unit.checks
        self.flow = self.unit.flow
        binding = patch.object(self.flow, "API", self.api.of("matt-flow"))
        binding.start()
        self.addCleanup(binding.stop)
        self.pick = {"entries": [{"path": "File.txt", "ranges": None}], "validators": ["a", "b"]}

    def test_partial_results_survive_and_only_missing_validator_is_repeated(self):
        first = report(["a", "b"], [finding("a"), finding("b")], ["b"])
        second = report(["b"], [finding("b", "A")])
        with patch.object(self.checks, "attempt", side_effect=[first, second]) as attempt:
            doc = self.checks.run(self.api, self.p.root, self.pick)
        self.assertEqual(["b"], attempt.call_args.args[3])
        self.assertEqual([finding("b", "A"), finding("a")], doc["violations"])
        self.assertEqual(10, doc["exit"])
        self.assertEqual({"a": ["File.txt"], "b": ["File.txt"]}, doc["coverage"])

    def test_a_validator_edit_cannot_make_its_retry_clean(self):
        seen = []

        def attempt(*args):
            seen.append((self.p.root / "File.txt").read_text())
            if len(seen) == 1:
                self.p.write("File.txt", "edited\n")
                return report(["a", "b"], [], ["a"])
            return report(["a", "b"], [finding("a")])

        with patch.object(self.checks, "attempt", side_effect=attempt):
            doc = self.checks.run(self.api, self.p.root, self.pick)
        self.assertEqual(["original\n", "original\n"], seen)
        self.assertEqual(10, doc["exit"])

    def test_a_validator_that_keeps_editing_the_input_blocks_the_scan(self):
        def attempt(*args):
            self.p.write("File.txt", "edited\n")
            return report(["a", "b"], [])

        with patch.object(self.checks, "attempt", side_effect=attempt) as calls:
            doc = self.checks.run(self.api, self.p.root, self.pick)
        self.assertEqual(2, calls.call_count)
        self.assertEqual(11, doc["exit"])
        self.assertIn("changed the checkout", self.checks.reason(doc))

    def test_filtered_and_case_resolved_entries_keep_the_callers_spelling(self):
        self.pick["entries"][0]["path"] = "file.txt"
        initial = report(["a", "b"], [])
        initial.update(aliases={"file.txt": "File.txt"}, coverage={"a": ["File.txt"], "b": []})
        rows = self.checks.outcomes(self.pick, initial, None, [])
        self.assertEqual([("file.txt", "clean"), ("file.txt", "not checked")],
                         [(r["path"], r["outcome"]) for r in rows])

    def test_silence_on_the_same_tree_and_lost_coverage_do_not_resolve_an_additional_finding(self):
        p = self.p
        initial = report(["a", "b"], [finding("a")])
        source = {"selection": self.pick, "commit": p.git("rev-parse", "HEAD"), "scan": initial}
        p.git("switch", "-qc", "task/2")
        fields = {"slot": str(p.root)}
        work = {"id": 2, "fields": fields, "sections": [{"name": "result", "text": "false 1: example"}]}
        skipped = report(["a", "b"], [])
        skipped["coverage"]["b"] = []
        attempts = [report(["a", "b"], [finding("b")]), report(["a", "b"], []),
                    skipped, report(["a", "b"], [])]
        with patch.object(self.flow, "tasks"), patch.object(self.checks, "attempt", side_effect=attempts):
            for _ in range(2):
                self.assertIn("2. ", self.unit.verify(self.api, work, source))
                self.assertNotIn("verified", fields)
            p.write("File.txt", "repaired\n")
            p.git("commit", "-qam", "repair")
            self.assertIn("not rechecked", self.unit.verify(self.api, work, source))
            self.assertNotIn("verified", fields)
            rows = self.checks.outcomes(self.pick, initial, None, fields["unchecked"])
            self.assertEqual("not checked", rows[1]["outcome"])
            self.assertEqual("", self.unit.verify(self.api, work, source))
        rows = self.checks.outcomes(self.pick, initial, fields["verified"], [])
        self.assertEqual(["false", "fixed"], [r["outcome"] for r in rows])
        self.assertEqual(2, rows[1]["fixed"][0]["number"])

    def test_owner_commit_is_checked_and_an_additional_false_finding_is_preserved(self):
        p, flow = self.p, self.flow
        initial = report(["a", "b"], [finding("a")])
        source = {"selection": self.pick, "commit": p.git("rev-parse", "HEAD"), "scan": initial}
        p.git("switch", "-qc", "task/2")
        p.write("File.txt", "fixed\n")
        p.git("commit", "-qam", "fix")
        result = "false 2: quoted example"
        fields = {"slot": str(p.root), "scan": 1, "additional": [finding("b")],
                  "verified": {"commit": p.git("rev-parse", "HEAD"), "result": result, "unchanged": False}}
        work = {"id": 2, "status": "done", "fields": fields, "sections": [{"name": "result", "text": result}]}

        def record(data):
            p.write("owners.json", "{}")
            p.git("add", "owners.json")
            p.git("commit", "-qm", "record")

        def show(cmd, tid, *args):
            if cmd == "show":
                return work if tid == "2" else {"fields": source}

        with patch.object(flow, "tasks", side_effect=show), patch.object(flow, "finish_work", record), \
                patch.object(self.checks, "attempt", return_value=report(["a", "b"], [finding("b")])) as attempt:
            self.unit.finish(self.api, {"task": work})
        attempt.assert_called_once()
        proof = fields["verified"]
        self.assertEqual(p.git("rev-parse", "HEAD"), proof["commit"])
        rows = self.checks.outcomes(self.pick, initial, proof, [])
        self.assertEqual(["fixed", "false"], [r["outcome"] for r in rows])
        self.assertEqual("quoted example", rows[1]["false"][0]["reason"])
