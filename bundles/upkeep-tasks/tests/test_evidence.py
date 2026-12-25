"""Validator evidence on real committed inputs. Each scripted attempt replaces a remote validator call."""
from unittest.mock import patch

from echo.testkit import TestCase, module


def finding(name, grade="B"):
    return {"validator": name, "path": "File.txt", "line": 1, "kind": "rule", "grade": grade, "why": "bad"}


def report(names, found, missed=()):
    return {"exit": 11 if missed else 10 if found else 0, "validators": names, "report": "report.md",
            "entries": [{"path": "File.txt", "ranges": None}], "coverage": {n: ["File.txt"] for n in names},
            "violations": found, "unchecked": [{"validator": n, "why": "offline"} for n in missed]}


class AssemblyEvidence(TestCase):
    tags = ("cpu-low", "disk-mid")

    def test_group_rechecked_through_its_member_even_if_the_manifest_is_outside_paths(self):
        member, manifest = "Game/Assets/Ext/D.cs", "Game/Assets/Core/Core.asmdef"
        gate = "max-assembly-lines"
        p = self.project(units=["upkeep-tasks", "unity-limits"], local={
            "requires": {"upkeep-tasks": ">=1", "unity-limits": ">=2", "script-gates": ">=2"},
            "configure": {"unity-limits": {"max_lines": 15},
                          "script-gates": {"validators": {gate: {"paths": ["Game/Assets/Ext"]}}}}},
            files={manifest: '{"name": "Game.Core"}', manifest + ".meta": "fileFormatVersion: 2\nguid: abc123\n",
                   "Game/Assets/Core/A.cs": "x\n" * 8, member: "x\n" * 8,
                   "Game/Assets/Ext/Ext.asmref": '{"reference": "GUID:abc123"}'})
        api = p.api("upkeep-tasks")
        unit = module("upkeep-tasks.upkeep")
        pick = {"entries": [{"path": member, "ranges": None}], "validators": [gate]}
        with patch.object(unit.flow, "API", api.of("matt-flow")), patch.object(unit.flow, "tasks"):
            initial = unit.checks.run(api, p.root, pick)
            self.assertEqual(10, initial["exit"], initial)
            violation, = initial["violations"]
            self.assertEqual((manifest, [member]), (violation["path"], violation["inputs"]))
            self.assertEqual("not checked", unit.checks.outcomes(pick, initial, None, [])[0]["outcome"])
            source = {"selection": pick, "commit": p.git("rev-parse", "HEAD"), "scan": initial}
            p.git("switch", "-qc", "task/2")
            p.write(member, "x\n" * 7)
            p.git("commit", "-qam", "shorten member")
            work = {"id": 2, "sections": [], "fields": {"slot": str(p.root)}}
            self.assertEqual("", unit.verify(api, work, source))
            proof = work["fields"]["verified"]
            self.assertEqual("fixed", unit.checks.outcomes(pick, initial, proof, [])[0]["outcome"])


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

    def test_reopening_at_the_same_commit_keeps_findings_from_the_blocked_scan(self):
        p = self.p
        head = p.git("rev-parse", "HEAD")
        previous = report(["a", "b"], [finding("a")], ["b"])
        fields = {"commit": head, "scan": previous, "slot": str(p.root), "selection": self.pick, "token": "abc"}
        task = {"id": 1, "fields": fields}
        p.git("switch", "-qc", self.unit.scan_branch(task))
        with patch.object(self.flow, "tasks", return_value=task), patch.object(self.flow, "dev_branch", return_value="main"), \
                patch.object(self.unit, "release"), patch.object(self.unit, "make_plan") as plan, \
                patch.object(self.checks, "attempt", return_value=report(["a", "b"], [])):
            self.unit.scan(self.api, 1)
        plan.assert_called_once()
        self.assertEqual([finding("a")], plan.call_args.args[1]["violations"])

    def test_duplicate_handler_names_are_incomplete_even_with_coverage(self):
        replies = [dict(report(["a"], []), handlers={"a": ["one:kind", "two:kind"]}) for _ in range(2)]
        with patch.object(self.checks, "attempt", side_effect=replies):
            doc = self.checks.run(self.api, self.p.root, {**self.pick, "validators": ["a"]})
        self.assertEqual(11, doc["exit"])
        self.assertIn("ambiguous validator", self.checks.reason(doc))

    def test_an_additional_finding_outside_the_range_requires_the_whole_file_after_revert(self):
        original = "example\n" * 20
        self.p.write("File.txt", original)
        self.p.git("commit", "-qam", "prepare a longer file")
        self.pick["entries"][0]["ranges"] = [[1, 1]]
        source = {"selection": self.pick, "commit": self.p.git("rev-parse", "HEAD"),
                  "scan": report(["a", "b"], [finding("a")])}
        self.p.git("switch", "-qc", "task/2")
        self.p.write("File.txt", original + "edit\n")
        self.p.write("other.txt", "repair")
        self.p.git("add", "other.txt")
        self.p.git("commit", "-qam", "repair both files")
        extra = dict(finding("b"), line=20)
        work = {"id": 2, "sections": [], "fields": {"slot": str(self.p.root)}}
        with patch.object(self.flow, "tasks"), patch.object(
                self.checks, "attempt", return_value=report(["a", "b"], [extra])) as attempt:
            self.assertIn("2. ", self.unit.verify(self.api, work, source))
            self.p.write("File.txt", original)
            self.p.git("commit", "-qam", "keep only the other repair")
            self.assertIn("2. ", self.unit.verify(self.api, work, source))
        self.assertEqual(["File.txt"], attempt.call_args.args[2])

    def test_a_reused_line_needs_a_new_explanation(self):
        source = {"selection": self.pick, "commit": self.p.git("rev-parse", "HEAD"),
                  "scan": report(["a", "b"], [finding("a")])}
        self.p.git("switch", "-qc", "task/2")
        self.p.write("File.txt", "real call\n")
        self.p.git("commit", "-qam", "replace example")
        work = {"id": 2, "sections": [{"name": "result", "text": "false 1: comment"}],
                "fields": {"slot": str(self.p.root)}}
        current = dict(finding("a"), why="real call")
        with patch.object(self.flow, "tasks"), patch.object(
                self.checks, "attempt", return_value=report(["a", "b"], [current])):
            message = self.unit.verify(self.api, work, source)
        self.assertIn("2. ", message)
        self.assertIn("real call", message)
        self.assertNotIn("verified", work["fields"])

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
