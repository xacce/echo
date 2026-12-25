"""Exercise the installed kind through gates run, with only a local script for a model."""
import json
import os
from pathlib import Path
from unittest.mock import patch

from echo.testkit import STAND_COMMANDS, STAND_PY, TestCase, module, stand_registry

PROFILE = {"grades": ["A", "B"], "kinds": ["DROP", "HIDE"], "sources": ["input"]}
FILE = "src/два слова.cs"
AGENT = r'''
import json, os, re, sys, time
from pathlib import Path

text = sys.stdin.read()
mode = os.environ.get("REVIEW_MODE")
out = Path(re.search(r"^OUT: (.+)$", text, re.M)[1].strip())
own = re.findall(r"^- (.+)$", text.split("OWN:")[-1].split("OUT: ")[0], re.M)
lines = json.loads(re.search(r"^LINES: (.+)$", text, re.M)[1])
assert sorted(lines) == sorted(own)
if mode == "change":
    Path(own[0]).write_text("changed\n", encoding="utf-8")
if mode in ("beside", "beside-edited"):
    r = api.run("gates", "run", [own[0], "--only", "idle", "--out", "beside"], capture_output=True, text=True)
    assert r.returncode == 0, r
    if mode == "beside-edited":
        Path("beside/report.md").write_text("edited", encoding="utf-8")
if mode == "missing":
    sys.exit(0)
if mode == "hang":
    with open(os.environ["STARTS"], "a") as f:
        f.write("x")
    time.sleep(60)
if mode == "told":  # this one knows no format: it fills in the records it is shown
    out.with_suffix(".told").write_text(text, encoding="utf-8")
    shown = [json.loads(row) for row in text.splitlines() if row.startswith('{"type"')]
    words = {k: json.loads(re.search(k + r": one of (\[.*?\])", text)[1])[-1] for k in ("grade", "kind", "source")}
    for r in shown:
        r.update({k: v for k, v in dict(words, path=own[0], line=2, check="two").items() if k in r})
        if r["type"] == "problem" and '"returns"' in text:
            r["returns"] = [2, own[0] + ":4"]
    out.write_text("".join(json.dumps(r) + "\n" for r in shown), encoding="utf-8")
    sys.exit(0)
records = []
for path in own:
    source = Path(path).read_text(encoding="utf-8").splitlines()
    for first, last in lines[path]:
        for n in range(first, last + 1):
            records.append(dict(type="problem", grade="A", kind="DROP", source="input", path=path,
                                line=n, check=source[n-1], reachable="parse", why="value lost"))
if mode == "kinds":
    records.extend([dict(records[0], grade="B"), dict(records[0], kind="HIDE")])
if mode == "grades":
    for r in records:
        r["grade"] = r["why"] = "Low" if (r["line"] + int(out.stem.rpartition("-")[2])) % 2 == 0 else "Medium"
if mode == "reject" or (mode == "flaky" and not out.with_suffix(".try1.jsonl").exists()):
    records.extend([dict(records[0], check="absent"), dict(records[0], path="outside.cs"), {"type": []}])
if mode == "copy":
    assert "AMBIGUOUS-FAILURE" in text
    records[0].update(kind="AMBIGUOUS-FAILURE", source="external input", line=1, check="one", returns=[2, 4])
if mode == "separator":
    records = records[:1]
    records[0]["why"] = "value\u2028lost"
    records.extend([dict(type="keep", path=path, line=2, check="two", reason="used"),
                    dict(type="finding", path=path, line=3, check="three", what="read"),
                    dict(type="summary", candidates=3, problems=1, keep=1, normal=0, findings=1)])
    out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records), encoding="utf-8-sig")
    sys.exit(0)
if mode != "summary":
    records.append(dict(type="summary", candidates=len(records), problems=len(records), keep=0, normal=0, findings=0))
out.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
if mode == "fail":
    sys.exit(5)
'''


class PromptGates(TestCase):
    tags = ("cpu-low", "disk-low")

    def start(self, profile=PROFILE, files=None, extra=None, disable=(), **settings):
        cfg = {"models": [{"model_tag": "review"}], "retries": 0, **settings}
        self.p = self.project(units=["llm-gates"], extra=extra, local={
            "requires": {"llm-gates": ">=1"}, "configure": {"llm-gates": cfg}, "commands": STAND_COMMANDS,
            "disable": list(disable)},
            files={"_echo/local/src/stand.py": STAND_PY, "_echo/local/stand/review.py": AGENT,
                   "_echo/local/llm-gates/check.md": "Review the input.",
                   "_echo/local/llm-gates/check.json": json.dumps(profile),
                   FILE: "one\ntwo\nthree\nfour\nfive\nsix\n", **(files or {})})
        stand_registry(self.p, {"review": "local stand review"})
        self.out = self.p.tmp / "reports"

    def gates(self, *args, code=10, **env):
        r = self.p.run("gates", "run", *args, "--out", str(self.out), env=env)
        doc = json.loads((self.out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(code, r.returncode, (doc, r.stdout, r.stderr))
        self.assertEqual(code, doc["exit"])
        return doc

    def test_coverage_contains_only_files_assigned_to_jobs(self):
        self.start(files={"skip.md": "text", "empty.cs": ""}, profile={**PROFILE, "extensions": [".cs"]})
        doc = self.gates(FILE, "skip.md", "empty.cs")
        self.assertEqual({"check": [FILE]}, doc["coverage"])

    def test_ranges_are_sized_by_asked_lines(self):
        self.start(max_lines=2)
        doc = self.gates(FILE + ":1-1,4-6")
        self.assertEqual(["check"], doc["validators"])
        self.assertEqual([1, 4, 5, 6], [v["line"] for v in doc["violations"]])
        self.assertEqual(2, len(list(self.out.rglob("*.jsonl"))))

    def test_long_file_context_does_not_consume_the_requested_line_budget(self):
        self.start(files={FILE: "".join(f"line {n}\n" for n in range(1, 5001))}, max_lines=3)
        doc = self.gates(FILE + ":120-120,4900-4904")
        # Inspect the stand-ins' actual answers before the report deduplicates overlapping work.
        answers = []
        for output in self.out.rglob("*.jsonl"):
            records = [json.loads(row) for row in output.read_text(encoding="utf-8").splitlines()]
            answers.append([r["check"] for r in records if r["type"] == "problem"])
        self.assertCountEqual([["line 120", "line 4900", "line 4901"],
                               ["line 4902", "line 4903", "line 4904"]], answers)
        self.assertEqual([120, 4900, 4901, 4902, 4903, 4904], [v["line"] for v in doc["violations"]])

    def test_bundle_and_script_share_a_report_even_if_local_passport_is_broken(self):
        bundle = self.temp_root() / "rules"
        (bundle / "llm-gates").mkdir(parents=True)
        (bundle / "llm-gates/rule.json").write_text(json.dumps(PROFILE), encoding="utf-8")
        (bundle / "llm-gates/rule.md").write_text("Review the input.", encoding="utf-8")
        (bundle / "unit.json").write_text(json.dumps({
            "name": "rules", "description": "Review inputs.", "api": 1, "requires": {"llm-gates": ">=1"}}),
            encoding="utf-8")
        script = self.temp_root() / "script"
        (script / "src").mkdir(parents=True)
        (script / "unit.json").write_text(json.dumps({
            "name": "script", "description": "Report a word.", "api": 1, "requires": {"gates": ">=1"},
            "contrib": {"gates:kinds": [{"id": "words", "run": "words:run"}]}}), encoding="utf-8")
        (script / "src/words.py").write_text("""
def run(api, payload):
    v = dict(validator="words", path=payload["entries"][0]["path"], kind="word", grade="B", why="long")
    return dict(validators=["words"], violations=[v], unchecked=[])
""", encoding="utf-8")
        self.start(extra=[bundle, script], files={"_echo/local/llm-gates/check.json": "{"})
        doc = self.gates(FILE + ":1-1", code=11)
        self.assertEqual(["check"], [u["validator"] for u in doc["unchecked"]])
        self.assertEqual(["rule", "words"], [v["validator"] for v in doc["violations"]])

    def test_whole_file_split_and_two_kinds_survive_in_project_output(self):
        self.start(max_lines=3)
        self.out = self.p.root / "artifacts"
        doc = self.gates(FILE, REVIEW_MODE="kinds")
        self.assertEqual(2, len(list(self.out.rglob("*.jsonl"))))
        self.assertEqual([1, 4], [v["line"] for v in doc["violations"] if v["kind"] == "HIDE"])
        self.assertEqual(["A"] * 8, [v["grade"] for v in doc["violations"]])

    def test_analysis_profile_copied_unchanged_can_report_the_function_head(self):
        profile = Path(__file__).resolve().parents[2] / "analysis/analysis-profiles"
        self.start(files={f"_echo/local/llm-gates/copied{ext}":
                          (profile / ("defensive-checks" + ext)).read_text(encoding="utf-8")
                          for ext in (".md", ".json")})
        doc = self.gates(FILE + ":4-4", "--only", "copied", REVIEW_MODE="copy")
        self.assertEqual(["copied"], doc["validators"])
        self.assertEqual([1], [v["line"] for v in doc["violations"]])

    def told(self, **profile) -> str:
        """The text of an agent whose records, made from that text alone, were all taken."""
        self.start({**PROFILE, **profile})
        violation, = self.gates(FILE, REVIEW_MODE="told")["violations"]
        self.assertEqual((FILE, 2, "B", "HIDE"), tuple(violation[k] for k in ("path", "line", "grade", "kind")))
        self.assertEqual([], list(self.out.rglob("*.rejected")))
        text, = self.out.rglob("*.told")
        return text.read_text(encoding="utf-8")

    def test_an_agent_is_told_the_format_its_records_are_checked_by(self):
        text = self.told()
        for type_, fields in module("llm-gates.records").TYPES.items():
            row, = [json.loads(row) for row in text.splitlines() if row.startswith(f'{{"type": "{type_}"')]
            self.assertEqual({"type", *fields}, set(row))
        self.assertNotIn("returns", text)

    def test_an_agent_is_told_of_returns_when_a_kind_needs_them(self):
        self.assertIn('kinds ["HIDE"], and no other, also has the field "returns"', self.told(returns_kinds=["HIDE"]))

    def test_passport_replaces_defaults_project_narrows_and_disables(self):
        self.start({**PROFILE, "extensions": [".rift"], "exclude": []},
                   {"src/Tests/a.rift": "abc", "src/b.rift": "bad", "other/c.rift": "bad",
                    "_echo/local/llm-gates/disabled.json": "broken", "_echo/local/llm-gates/disabled.md": "skip"},
                   validators={"check": {"paths": ["src"], "exclude": ["src/b.rift"],
                                         "models": [{"model_tag": "review"}]}, "disabled": {"off": True}},
                   models=[{"model_tag": "unknown"}])
        doc = self.gates("src", "other")
        self.assertEqual(["check"], doc["validators"])
        self.assertEqual(["src/Tests/a.rift"], [v["path"] for v in doc["violations"]])

    def test_paths_name_the_root_or_a_folder_in_any_spelling(self):
        self.start(validators={"root": {"paths": ["."]}, "folder": {"paths": ["./src/"]},
                               "none": {"paths": ["."], "exclude": ["./src"]}, "check": {"off": True}},
                   files={f"_echo/local/llm-gates/{name}{ext}": text for name in ("root", "folder", "none")
                          for ext, text in ((".json", json.dumps(PROFILE)), (".md", "Review the input."))})
        doc = self.gates(FILE + ":1-1")
        self.assertEqual(["folder", "none", "root"], doc["validators"])
        self.assertEqual(["folder", "root"], sorted(v["validator"] for v in doc["violations"]))

    def test_empty_paths_are_incomplete(self):
        self.start(validators={"check": {"paths": []}})
        doc = self.gates(FILE, code=11)
        self.assertEqual(["check"], [u["validator"] for u in doc["unchecked"]])
        self.assertIn("configure.llm-gates.validators.check.paths is empty", doc["unchecked"][0]["why"])

    def test_builtin_exclusions_follow_analysis_platform_case_rules(self):
        mixed = ["Test/A.cs", "src/Obj/A.cs", "src/a.Test.ts"]
        files = mixed + ["src/app.cs", "obj/b.cs", "src/b.test.ts"]
        self.start(files={path: "one" for path in files})
        doc = self.gates(*files)
        expected = ["src/app.cs"] if os.name == "nt" else ["src/app.cs", *mixed]
        self.assertCountEqual(expected, [v["path"] for v in doc["violations"]])

    def test_explicit_patterns_match_from_the_root_with_case_preserved(self):
        patterns = ["*/Tests/*", "src/foo.cs"]
        self.start({**PROFILE, "exclude": patterns},
                   files={"Tests/a.cs": "a", "src/Tests/b.cs": "b", "src/Foo.cs": "c", "src/bar.cs": "d"},
                   validators={"check": {"paths": ["Tests", "src/Foo.cs", "src/Tests", "src/BAR.cs"],
                                         "exclude": ["*/Tests/*", "src/FOO.cs"]}})
        doc = self.gates("Tests", "src")
        self.assertCountEqual(["Tests/a.cs", "src/Foo.cs"], [v["path"] for v in doc["violations"]])

    def test_empty_selection_only_discovers_enabled_names(self):
        self.start(validators={"chekc": {}, "skip": {"off": True}},
                   files={"_echo/local/llm-gates/skip.json": "broken", "_echo/local/llm-gates/skip.md": "skip"})
        doc = self.gates("--changed-from", "HEAD", "--only", "check", code=0)
        self.assertEqual(([], []), (doc["entries"], doc["unchecked"]))
        for name in ("skip", "chekc"):
            doc = self.gates("--changed-from", "HEAD", "--only", name, code=11)
            self.assertEqual([name], [u["validator"] for u in doc["unchecked"]])

    def test_unicode_line_separator_inside_json_string_preserves_violation(self):
        self.start()
        doc = self.gates(FILE + ":1-3", REVIEW_MODE="separator")
        self.assertEqual(["value\u2028lost"], [v["why"] for v in doc["violations"]])

    def test_settings_of_an_unknown_validator_are_incomplete_unless_only_leaves_it_out(self):
        self.start(validators={"chekc": {"paths": ["src"]}})
        doc = self.gates(FILE + ":1-1", code=11)
        self.assertEqual(["check"], doc["validators"])
        self.assertEqual([("chekc", "configure.llm-gates.validators.chekc: no validator of this name")],
                         [(u["validator"], u["why"]) for u in doc["unchecked"]])
        self.assertEqual(1, len(doc["violations"]))
        self.gates(FILE + ":1-1", "--only", "check")

    def test_settings_of_a_disabled_validator_may_stay(self):
        bundle = self.temp_root() / "rules"
        (bundle / "llm-gates").mkdir(parents=True)
        (bundle / "llm-gates/rule.json").write_text(json.dumps(PROFILE), encoding="utf-8")
        (bundle / "llm-gates/rule.md").write_text("Review the input.", encoding="utf-8")
        (bundle / "unit.json").write_text(json.dumps({
            "name": "rules", "description": "Review inputs.", "api": 1, "requires": {"llm-gates": ">=1"}}),
            encoding="utf-8")
        self.start(extra=[bundle], disable=["rules:llm-gates/rule.md"], validators={"rule": {"notes": "later"}})
        doc = self.gates(FILE + ":1-1")
        self.assertEqual((["check"], []), (doc["validators"], doc["unchecked"]))

    def test_extensions_are_the_ending_of_the_name_in_any_case(self):
        self.start({**PROFILE, "extensions": [".G.cs"]}, {"src/Foo.g.cs": "a", "src/Bar.g.CS": "b"})
        doc = self.gates("src")
        self.assertEqual(["src/Bar.g.CS", "src/Foo.g.cs"], sorted(v["path"] for v in doc["violations"]))

    def test_empty_extensions_are_incomplete(self):
        self.start({**PROFILE, "extensions": []})
        doc = self.gates(FILE, code=11)
        self.assertIn("extensions is empty", doc["unchecked"][0]["why"])

    def test_the_gravest_grade_is_the_first_in_the_passport(self):
        self.start({**PROFILE, "grades": ["High", "Medium", "Low"]}, models=[{"model_tag": "review"}] * 2)
        doc = self.gates(FILE + ":1-2", REVIEW_MODE="grades")
        self.assertEqual(2, len(list(self.out.rglob("*.jsonl"))))
        self.assertEqual([(1, "Medium", "Medium"), (2, "Medium", "Medium")],
                         [(v["line"], v["grade"], v["why"]) for v in doc["violations"]])

    def test_no_matching_files_still_answers_for_the_name(self):
        self.start(files={"Tests/a.cs": "test", "src/a.rift": "ignored"})
        doc = self.gates("Tests", "src/a.rift", code=0)
        self.assertEqual(["check"], doc["validators"])
        self.assertFalse(list(self.out.rglob("jobs.json")))

    def test_retries_rejected_majority_and_retains_final_valid_records(self):
        self.start(retries=1)
        doc = self.gates(FILE + ":1-1", code=11, REVIEW_MODE="reject")
        self.assertIn("rejected 3 of 4", doc["unchecked"][0]["why"])
        self.assertEqual(1, len(doc["violations"]))
        self.assertEqual(2, len(list(self.out.rglob("*.jsonl"))))

    def test_exactly_half_rejected_does_not_retry_or_mark_incomplete(self):
        self.start(retries=1)
        doc = self.gates(FILE + ":1-3", REVIEW_MODE="reject")
        self.assertEqual([], doc["unchecked"])
        self.assertEqual([1, 2, 3], [v["line"] for v in doc["violations"]])
        self.assertEqual(1, len(list(self.out.rglob("*.jsonl"))))

    def test_successful_retry_replaces_bad_output(self):
        self.start(retries=1)
        doc = self.gates(FILE + ":1-1", REVIEW_MODE="flaky")
        self.assertEqual([], doc["unchecked"])
        self.assertEqual(2, len(list(self.out.rglob("*.jsonl"))))

    def test_agent_failures_are_incomplete(self):
        self.start()
        for mode, why in [("missing", "no output"), ("summary", "no summary"), ("fail", "agent exit code")]:
            with self.subTest(mode=mode):
                doc = self.gates(FILE + ":1-1", code=11, REVIEW_MODE=mode)
                self.assertIn(why, doc["unchecked"][0]["why"])

    def test_timeout_is_not_retried(self):
        self.start(timeout=10, retries=1)
        starts = self.p.tmp / "starts"
        doc = self.gates(FILE, code=11, REVIEW_MODE="hang", STARTS=str(starts))
        self.assertIn("timed out", doc["unchecked"][0]["why"])
        self.assertEqual("x", starts.read_text())

    def test_change_even_to_an_already_modified_file_is_incomplete(self):
        self.start()
        self.p.write(FILE, "dirty\n")
        doc = self.gates(FILE, code=11, REVIEW_MODE="change")
        self.assertIn("changed the working tree", doc["unchecked"][0]["why"])

    def test_snapshot_refreshes_when_another_run_removes_listed_reports(self):
        self.start()
        prompts = module("llm-gates.prompts")
        report = module("gates.report")
        folder = self.p.root / "beside"
        doc = dict(result="clean", exit=0, only=None, entries=[], validators=[], violations=[], unchecked=[])
        with report.output(folder):
            report.write(folder, doc)
        before = prompts._snapshot(self.p.root)
        inputs = prompts.gates.inputs
        listings = []

        def reuse(root, names):
            listings.append(set(names))
            if len(listings) == 1:
                with report.output(folder):
                    return inputs(root, names)
            return inputs(root, names)

        with patch.object(prompts.gates, "inputs", reuse):
            self.assertEqual(before, prompts._snapshot(self.p.root))
        reports = {"beside/report.md", "beside/report.json"}
        self.assertTrue(reports <= listings[0])
        self.assertTrue(reports.isdisjoint(listings[1]))
        with report.output(folder):
            report.write(folder, doc)
        (folder / "report.md").write_text("edited", encoding="utf-8")
        self.assertEqual({"beside/report.md"}, prompts._snapshot(self.p.root).keys() - before.keys())

    def test_snapshot_retries_if_report_disappears_during_hash_check(self):
        self.start()
        prompts = module("llm-gates.prompts")
        report = module("gates.report")
        folder = self.p.root / "beside"
        before = prompts._snapshot(self.p.root)
        with report.output(folder):
            report.write(folder, dict(result="clean", exit=0, only=None, entries=[], validators=[],
                                      violations=[], unchecked=[]))
        read = Path.read_bytes

        def remove_before_read(path):
            if path == folder / "report.md":
                path.unlink()
            return read(path)

        with patch.object(Path, "read_bytes", remove_before_read):
            self.assertEqual(before, prompts._snapshot(self.p.root))
        self.assertFalse((folder / "report.md").exists())

    def test_snapshot_between_publications_ignores_only_unedited_reports(self):
        self.start()
        prompts = module("llm-gates.prompts")
        report = module("gates.report")
        folder = self.p.root / "beside"
        before = prompts._snapshot(self.p.root)
        publish = report._publish
        snapshots = []

        def observe(source, target):
            publish(source, target)
            if target.name == "report.md":
                self.assertFalse((folder / "report.json").exists())
                snapshots.append(prompts._snapshot(self.p.root))
                target.write_text("edited", encoding="utf-8")
                snapshots.append(prompts._snapshot(self.p.root))

        with report.output(folder), patch.object(report, "_publish", observe):
            report.write(folder, dict(result="clean", exit=0, only=None, entries=[], validators=[],
                                      violations=[], unchecked=[]))
        clean, edited = snapshots
        self.assertEqual(before, clean)
        self.assertEqual({"beside/report.md"}, edited.keys() - before.keys())
        self.assertEqual(edited, prompts._snapshot(self.p.root))

    def test_another_run_writing_its_report_inside_the_project_is_no_change_of_the_agents(self):
        self.start(files={"_echo/local/llm-gates/idle.json": json.dumps(PROFILE),
                          "_echo/local/llm-gates/idle.md": "Review the input."},
                   validators={"idle": {"paths": ["nowhere"]}})
        doc = self.gates(FILE + ":1-1", "--only", "check", REVIEW_MODE="beside")
        self.assertTrue((self.p.root / "beside/report.json").is_file())
        self.assertEqual([], doc["unchecked"])
        # A report somebody edited is a file of the project again. The other run would refuse to replace it.
        doc = self.gates(FILE + ":1-1", "--only", "check", code=11, REVIEW_MODE="beside-edited")
        self.assertEqual(["agents changed the working tree: beside/report.md"], [u["why"] for u in doc["unchecked"]])
