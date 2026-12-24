"""script-gates: a validator is a passport and a script in a data point dir, run by `gates run`."""
import json
from pathlib import Path

from echo import build
from echo.testkit import TestCase, temp_root, remove_tree

DIR = "_echo/local/script-validators"

# Finds the word BAD on the asked lines and keeps what it was given beside itself in the project.
FINDS_BAD = '''
import json
import sys
from pathlib import Path

given = json.load(sys.stdin)
Path("given.log").write_text(json.dumps({**given, "cwd": str(Path.cwd()), "python": sys.executable}),
                             encoding="utf-8")
for e in given["entries"]:
    lines = Path(e["path"]).read_text(encoding="utf-8", errors="replace").split("\\n")
    for first, last in e["ranges"] or [[1, len(lines)]]:
        for n in range(first, min(last, len(lines)) + 1):
            if "BAD" in lines[n - 1]:
                print(json.dumps({"path": e["path"], "line": n, "kind": "word", "grade": "B", "why": "holds BAD"}))
'''


def passport(**more) -> str:
    return json.dumps({"kinds": ["word"], "grades": ["A", "B"], "description": "no BAD word", **more})


def validator(name: str, script: str = FINDS_BAD, at: str = DIR, **more) -> dict:
    return {f"{at}/{name}.json": passport(**more), f"{at}/{name}.py": script}


def emits(*records, code: int = 0) -> str:
    """A script that prints `records` (a str as it is, else its JSON) and exits with `code`."""
    lines = [r if isinstance(r, str) else json.dumps(r) for r in records]
    return f"import sys\nfor line in {lines!r}:\n    print(line)\nsys.exit({code})\n"


def record(path: str = "a.txt", **more) -> dict:
    return {"path": path, "line": 1, "kind": "word", "grade": "B", "why": "said", **more}


class ScriptCase(TestCase):
    tags = ("cpu-low", "disk-low")

    def start(self, files, local=None, **kw):
        self.p = self.project(units=["script-gates"], files=files,
                              local={"requires": {"script-gates": ">=1"}, **(local or {})}, **kw)
        self.runs = 0

    def unit(self, files: dict) -> Path:
        """The source of a unit `word-rules` holding `files` as its validators."""
        tmp = temp_root()
        self.addCleanup(remove_tree, tmp)
        unit = tmp / "word-rules"
        files = {"unit.json": json.dumps({"name": "word-rules", "description": "validators.", "api": 1,
                                          "requires": {"script-gates": ">=1"}}), **files}
        for rel, text in files.items():
            (unit / rel).parent.mkdir(parents=True, exist_ok=True)
            (unit / rel).write_text(text, encoding="utf-8")
        return unit

    def configure(self, **settings):
        doc = self.p.local_doc()
        doc["configure"] = {"script-gates": settings}
        self.p.write("_echo/local/unit.json", json.dumps(doc))

    def gates(self, *argv, code, env=None):
        self.runs += 1
        out = self.p.tmp / f"out{self.runs}"
        r = self.p.run("gates", "run", "--out", str(out), *argv, env=env)
        self.assertEqual(code, r.returncode, r.stdout + r.stderr)
        return json.loads((out / "report.json").read_text(encoding="utf-8"))

    def given(self) -> dict:
        return json.loads((self.p.root / "given.log").read_text(encoding="utf-8"))

    def found(self, doc) -> list[tuple]:
        return [(v["validator"], v["path"], v["line"]) for v in doc["violations"]]

    def reasons(self, doc) -> str:
        return "\n".join(u["why"] for u in doc["unchecked"])


class RunTest(ScriptCase):
    def test_coverage_excludes_files_outside_the_script_filter(self):
        self.start({**validator("python", extensions=[".py"]), "a.py": "ok\n", "AGENTS.md": "BAD\n"})
        doc = self.gates("a.py", "AGENTS.md", code=0)
        self.assertEqual({"python": ["a.py"]}, doc["coverage"])

    def test_two_files_of_the_project_are_a_validator(self):
        self.start({**validator("no-bad"), "Assets/Foo.cs": "BAD\nok\nBAD\n"})
        doc = self.gates("Assets/Foo.cs:2-3", code=10)
        self.assertEqual([("no-bad", "Assets/Foo.cs", 3)], self.found(doc))
        self.assertEqual(["no-bad"], doc["validators"])
        given = self.given()
        self.assertEqual([{"path": "Assets/Foo.cs", "ranges": [[2, 3]]}], given["entries"])
        self.assertEqual({}, given["settings"])
        self.assertIn("Assets/Foo.cs", given["all_files"])
        root = self.p.root.resolve()
        self.assertEqual(root, Path(given["root"]).resolve())
        self.assertEqual(root, Path(given["cwd"]).resolve())

    def test_a_unit_brings_validators_with_no_agents_unit(self):
        unit = self.unit(validator("no-bad", at="script-validators"))
        self.start({"a.txt": "BAD\n"}, extra=[unit])
        doc = self.gates("a.txt", code=10)
        self.assertEqual([("no-bad", "a.txt", 1)], self.found(doc))
        units = json.loads(self.p.set_path.read_text(encoding="utf-8"))["units"]
        self.assertCountEqual(["gates", "script-gates", "word-rules"], units)

    def test_names_with_spaces_and_cyrillic_reach_the_script_and_come_back(self):
        name = "Папка с пробелом/Файл.txt"
        self.start({**validator("no-bad"), name: "BAD\n"})
        self.assertEqual([("no-bad", name, 1)], self.found(self.gates(name, code=10)))

    def test_a_list_far_over_a_pipes_buffer_reaches_the_script_whole(self):
        names = [f"Assets/{'long name ' * 8}{i:04}.asset" for i in range(1000)]
        self.start({**validator("no-bad"), **dict.fromkeys(names, "ok\n"), names[-1]: "BAD\n"})
        self.assertEqual([("no-bad", names[-1], 1)], self.found(self.gates("Assets", code=10)))
        given = self.given()
        self.assertEqual(names, [e["path"] for e in given["entries"]])
        self.assertLessEqual(set(names), set(given["all_files"]))
        self.assertGreater(len(json.dumps(given)), 128 * 1024)

    def test_only_runs_the_named_validator(self):
        self.start({**validator("no-bad"), **validator("broken", "raise SystemExit(5)"), "a.txt": "BAD\n"})
        doc = self.gates("a.txt", "--only", "no-bad", code=10)
        self.assertEqual(["no-bad"], doc["validators"])

    def test_without_extensions_every_kind_of_file_is_given(self):
        self.start({**validator("all"), **validator("code", extensions=[".CS"], exclude=["Third/*"]),
                    "Assets/x.png": "BAD\n", "Assets/y.cs": "BAD\n", "Third/z.cs": "BAD\n"})
        doc = self.gates("Assets", "Third", code=10)
        self.assertCountEqual([("all", "Assets/x.png", 1), ("all", "Assets/y.cs", 1), ("all", "Third/z.cs", 1),
                               ("code", "Assets/y.cs", 1)], self.found(doc))

    def test_a_validator_with_nothing_to_check_is_not_started(self):
        self.start({**validator("code", "raise SystemExit(5)", extensions=[".cs"]), "a.txt": "ok\n"})
        doc = self.gates("a.txt", code=0)
        self.assertEqual(["code"], doc["validators"])

    def test_the_projects_settings_cover_exclude_switch_off_and_reach_the_script(self):
        self.start({**validator("no-bad"), **validator("off", "raise SystemExit(5)"),
                    "src/a.txt": "BAD\n", "src/gen/b.txt": "BAD\n", "doc/c.txt": "BAD\n"})
        self.configure(validators={"no-bad": {"paths": ["src"], "exclude": ["*/gen/*"], "settings": {"word": 1}},
                                   "off": {"enabled": False}})
        doc = self.gates("--all", code=10)
        self.assertEqual([("no-bad", "src/a.txt", 1)], self.found(doc))
        self.assertEqual(["no-bad"], doc["validators"])
        self.assertEqual({"word": 1}, self.given()["settings"])

    def test_the_root_and_a_leading_dot_slash_are_spelled_in_paths_and_excludes(self):
        spelled = {"dot": ".", "slash": "./", "folder": "./src", "twice": "././src/"}
        files = {"src/main.py": "BAD\n", "doc/a.txt": "BAD\n"}
        for name in spelled:
            files |= validator(f"in-{name}") | validator(f"out-{name}")
        files |= validator("passport-out", exclude=["./src"])
        self.start(files)
        self.configure(validators={**{f"in-{n}": {"paths": [p]} for n, p in spelled.items()},
                                   **{f"out-{n}": {"exclude": [p]} for n, p in spelled.items()}})
        doc = self.gates("src", "doc", code=10)
        both = ["src/main.py", "doc/a.txt"]
        expected = {"in-dot": both, "in-slash": both, "in-folder": both[:1], "in-twice": both[:1],
                    "out-folder": both[1:], "out-twice": both[1:], "passport-out": both[1:]}
        self.assertCountEqual([(n, path, 1) for n, paths in expected.items() for path in paths], self.found(doc))

    def test_two_stars_and_a_slash_are_any_number_of_folders_none_too(self):
        every = ["a.cs", "Assets/Foo.cs", "Assets/a/Foo.cs", "Generated/x.cs", "Assets/Generated/y.cs",
                 "Assets/a/Generated/z.cs"]
        files = dict.fromkeys(every, "BAD\n")
        for name in ("under", "anywhere", "nested", "mine"):
            files |= validator(name)
        files |= validator("theirs", exclude=["**/Generated/**"])
        self.start(files)
        self.configure(validators={"under": {"paths": ["Assets/**/*.cs"]}, "anywhere": {"paths": ["**/*.cs"]},
                                   "nested": {"paths": ["./**/Assets/**/Generated/**"]},
                                   "mine": {"exclude": ["**/Generated/**"]}})
        doc = self.gates("a.cs", "Assets", "Generated", code=10)
        plain = every[:3]
        expected = {"under": [f for f in every if f.startswith("Assets/")], "anywhere": every, "nested": every[4:],
                    "mine": plain, "theirs": plain}
        self.assertCountEqual([(n, path, 1) for n, paths in expected.items() for path in paths], self.found(doc))

    def test_an_empty_selection_asks_for_names_and_reads_no_passport(self):
        self.start({**validator("good", "raise SystemExit(5)"), f"{DIR}/bad.json": "{", f"{DIR}/bad.py": "",
                    f"{DIR}/alone.py": ""})
        self.configure(validators={"good": {"paths": []}, "nobody": {}})
        self.p.git("commit", "-qam", "settings")  # nothing differs from HEAD: the selection is empty
        for name in ("good", "bad", "alone"):
            doc = self.gates("--changed-from", "HEAD", "--only", name, code=0)
            self.assertEqual(([], []), (doc["entries"], doc["unchecked"]))
        doc = self.gates("--changed-from", "HEAD", "--only", "typo", code=11)
        self.assertEqual(["typo"], [u["validator"] for u in doc["unchecked"]])

    def test_the_owners_permission_does_not_reach_a_script(self):
        script = 'import os, pathlib\npathlib.Path("owner.log").write_text(repr(os.environ.get("ECHO_OWNER")))\n'
        self.start({**validator("env", script), "a.txt": "ok\n"})
        self.gates("a.txt", code=0, env={"ECHO_OWNER": "1"})
        self.assertEqual("None", (self.p.root / "owner.log").read_text())

    def test_settings_of_a_validator_no_unit_has_are_incomplete(self):
        self.start({**validator("no-bad"), "a.txt": "ok\n"})
        self.configure(validators={"no-bda": {"enabled": False}})
        doc = self.gates("a.txt", code=11)
        self.assertIn("no-bda", self.reasons(doc))


class BrokenTest(ScriptCase):
    def test_a_crash_keeps_the_valid_records_and_says_why(self):
        self.start({**validator("boom", emits(record(), code=3)), "a.txt": "ok\n"})
        doc = self.gates("a.txt", code=11)
        self.assertEqual([("boom", "a.txt", 1)], self.found(doc))
        self.assertEqual(["boom"], [u["validator"] for u in doc["unchecked"]])
        self.assertIn("exit code 3", self.reasons(doc))

    def test_bad_records_are_not_taken_and_the_valid_ones_are(self):
        bad = ["not json", record(kind="other"), record(grade="Z"), record(path="nowhere.txt"), record(line=0),
               record(extra=1), {"path": "a.txt"}, []]
        self.start({**validator("odd", emits(record(line=None), *bad)), "a.txt": "ok\n"})
        doc = self.gates("a.txt", code=11)
        self.assertEqual([("odd", "a.txt", None)], self.found(doc))
        why = self.reasons(doc)
        self.assertIn("8 bad records", why)
        self.assertIn("line 2", why)

    def test_a_record_without_a_line_is_about_the_whole_file(self):
        whole = {"path": "a.txt", "kind": "word", "grade": "B", "why": "said"}
        self.start({**validator("meta", emits(whole)), "a.txt": "ok\n"})
        self.assertEqual([("meta", "a.txt", None)], self.found(self.gates("a.txt", code=10)))

    def test_an_unknown_kind_names_it(self):
        self.start({**validator("odd", emits(record(kind="other"))), "a.txt": "ok\n"})
        self.assertIn("'other'", self.reasons(self.gates("a.txt", code=11)))

    def test_a_script_past_the_timeout_is_stopped(self):
        script = emits(record()).replace("sys.exit(0)", "sys.stdout.flush()\nimport time\ntime.sleep(60)")
        self.start({**validator("slow", script), "a.txt": "ok\n"})
        self.configure(timeout=4)
        doc = self.gates("a.txt", code=11)
        self.assertEqual([("slow", "a.txt", 1)], self.found(doc))
        self.assertIn("4 seconds", self.reasons(doc))

    def test_an_unknown_key_of_a_passport_names_the_file_and_stops_no_other(self):
        self.start({**validator("no-bad"), **validator("odd", extension=[".cs"]), "a.txt": "BAD\n"})
        doc = self.gates("a.txt", code=11)
        self.assertEqual([("no-bad", "a.txt", 1)], self.found(doc))
        why = self.reasons(doc)
        self.assertIn(f"{DIR}/odd.json", why)
        self.assertIn("extension", why)

    def test_a_broken_passport_names_the_file_and_what_is_wrong(self):
        self.start({f"{DIR}/cut.json": "{", f"{DIR}/cut.py": "", f"{DIR}/list.json": "[]", f"{DIR}/list.py": "",
                    f"{DIR}/bare.json": json.dumps({"kinds": "word", "grades": []}), f"{DIR}/bare.py": "",
                    "a.txt": "ok\n"})
        doc = self.gates("a.txt", code=11)
        why = {u["validator"]: u["why"] for u in doc["unchecked"]}
        self.assertCountEqual(["cut", "list", "bare"], why)
        for name in why:
            self.assertIn(f"{DIR}/{name}.json", why[name])
        for part in ("'kinds' is a list", "'grades' is empty", "missing key 'description'"):
            self.assertIn(part, why["bare"])

    def test_a_passport_or_a_script_alone_is_incomplete(self):
        self.start({f"{DIR}/no-script.json": passport(), f"{DIR}/no-passport.py": "",
                    f"{DIR}/lib/helper.py": "", f"{DIR}/README.md": "", "a.txt": "ok\n"})
        doc = self.gates("a.txt", code=11)
        self.assertCountEqual(["no-script", "no-passport"], [u["validator"] for u in doc["unchecked"]])

    def test_names_that_differ_in_case_are_two_halves_alone(self):
        self.start({**validator("no-bad"), f"{DIR}/Foo.json": passport(), f"{DIR}/foo.py": "", "a.txt": "BAD\n"})
        doc = self.gates("a.txt", code=11)
        self.assertEqual([("no-bad", "a.txt", 1)], self.found(doc))
        self.assertCountEqual(["Foo", "foo"], [u["validator"] for u in doc["unchecked"]])
        self.assertIn("has no Foo.py beside it", self.reasons(doc))

    def test_one_name_from_two_units_is_run_by_neither(self):
        unit = self.unit(validator("no-bad", at="script-validators"))
        self.start({**validator("no-bad"), "a.txt": "BAD\n"}, extra=[unit])
        doc = self.gates("a.txt", code=11)
        self.assertEqual([], doc["violations"])
        why = self.reasons(doc)
        self.assertIn("word-rules", why)
        self.assertIn(f"{DIR}/no-bad.json", why)


class EchoTest(ScriptCase):
    def test_disable_of_either_file_turns_the_validator_off(self):
        self.start({**validator("no-bad"), **validator("one", "raise SystemExit(5)"),
                    **validator("two", "raise SystemExit(5)"), "a.txt": "BAD\n"},
                   local={"disable": ["local:script-validators/one.py", "local:script-validators/two.json"]})
        doc = self.gates("a.txt", code=10)
        self.assertEqual(["no-bad"], doc["validators"])

    def test_the_settings_of_a_disabled_validator_are_no_fault(self):
        unit = self.unit(validator("theirs", "raise SystemExit(5)", at="script-validators"))
        self.start({**validator("no-bad"), **validator("two", "raise SystemExit(5)"), "a.txt": "BAD\n"}, extra=[unit],
                   local={"disable": ["local:script-validators/two.json",
                                      "word-rules:script-validators/theirs.json",
                                      "word-rules:script-validators/theirs.py"]})
        self.configure(validators={"two": {"exclude": ["gen"]}, "theirs": {"exclude": ["gen"]}})
        self.assertEqual(["no-bad"], self.gates("a.txt", code=10)["validators"])

    def test_disable_of_one_file_turns_off_a_validator_whose_other_file_is_overridden(self):
        unit = self.unit({**validator("rule", "raise SystemExit(5)", at="script-validators"),
                          **validator("other", "raise SystemExit(5)", at="script-validators")})
        self.start({**validator("no-bad"), "_echo/local/for_rule.py": "raise SystemExit(5)",
                    "_echo/local/for_other.json": passport(), "a.txt": "BAD\n"}, extra=[unit])
        doc = self.p.local_doc()
        doc["disable"], doc["override"] = [], {}
        for name, gone, mine in (("rule", "json", "py"), ("other", "py", "json")):
            base = build.sha(build.content(unit / "script-validators" / f"{name}.{mine}"))
            doc["disable"].append(f"word-rules:script-validators/{name}.{gone}")
            doc["override"][f"word-rules:script-validators/{name}.{mine}"] = {"file": f"for_{name}.{mine}", "base": base}
        self.p.write("_echo/local/unit.json", json.dumps(doc))
        self.assertEqual(["no-bad"], self.gates("a.txt", code=10)["validators"])

    def test_override_replaces_the_script(self):
        self.start({**validator("no-bad", "raise SystemExit(5)"), "_echo/local/mine.py": FINDS_BAD, "a.txt": "BAD\n"})
        doc = self.p.local_doc()
        base = build.sha(build.content(self.p.root / DIR / "no-bad.py"))
        doc["override"] = {"local:script-validators/no-bad.py": {"file": "mine.py", "base": base}}
        self.p.write("_echo/local/unit.json", json.dumps(doc))
        self.assertEqual([("no-bad", "a.txt", 1)], self.found(self.gates("a.txt", code=10)))
