"""gates: what is asked becomes entries, every kind of gate runs on them, one report and one exit code."""
import json
import os
import time
import unittest
from pathlib import Path

from echo.testkit import TestCase

# A project's own kind of gate, `words`: two gates, each a word no asked line may hold. It keeps what it was given.
WORDS = '''
import json
from pathlib import Path

GATES = {"no-bad": "BAD", "no-worse": "WORSE"}


def run(api, payload):
    out = Path(payload["out"])
    out.mkdir(parents=True)
    (out / "payload.json").write_text(json.dumps(payload), encoding="utf-8")
    held = [g for g in GATES if payload["only"] is None or g in payload["only"]]
    found = []
    for e in payload["entries"]:
        lines = (api.project.root / e["path"]).read_text(encoding="utf-8").split("\\n")
        for first, last in e["ranges"] or [[1, len(lines)]]:
            for n in range(first, last + 1):
                found += [{"validator": g, "path": e["path"], "line": n, "kind": "word", "grade": "B",
                           "why": f"holds {GATES[g]}"} for g in held if GATES[g] in lines[n - 1]]
    return {"validators": held, "violations": found, "unchecked": []}
'''

# A second kind that answers what the test wrote into answer.py's `answer`.
OTHER = '''
def run(api, payload):
    scope = {}
    exec((api.project.root / "answer.py").read_text(encoding="utf-8"), scope)
    return scope["answer"](payload)
'''

CALLER = '''
import json
from echo_ext.gates import gates


def run(api, argv):
    doc = gates.run(api, argv, only=["no-bad"])
    assert doc["exit"] == gates.VIOLATIONS, doc
    print(json.dumps(doc))
'''

WORDS_KIND = {"id": "words", "run": "words:run"}
OTHER_KIND = {"id": "other", "run": "other:run"}


class GatesCase(TestCase):
    tags = ("cpu-low", "disk-low")

    def start(self, kinds=(WORDS_KIND,), files=None):
        self.p = self.project(units=["gates"], local={
            "requires": {"gates": ">=1"}, "commands": {"call": "caller:run"},
            "contrib": {"gates:kinds": list(kinds)}},
            files={"_echo/local/src/words.py": WORDS, "_echo/local/src/other.py": OTHER,
                   "_echo/local/src/caller.py": CALLER, **(files or {})})
        self.out = self.p.tmp / "out"

    def gates(self, *argv, code, **kw):
        """`gates run ... --out`: its report.json."""
        r = self.p.run("gates", "run", "--out", str(self.out), *argv, **kw)
        self.assertEqual(code, r.returncode, r.stdout + r.stderr)
        doc = json.loads((self.out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(code, doc["exit"])
        self.stderr = r.stderr
        return doc

    def given(self):
        """What the kind `words` got."""
        payload, = self.out.glob(".gates-runs/run-*/local.words/payload.json")
        return json.loads(payload.read_text(encoding="utf-8"))

    def asked(self, *argv, code=0, **kw):
        """The entries a run makes of `argv`, as {path: ranges}."""
        self.out = self.p.tmp / f"out{time.monotonic_ns()}"
        doc = self.gates(*argv, code=code, **kw)
        return {e["path"]: e["ranges"] for e in doc["entries"]}


class ReportTest(GatesCase):
    def test_a_kind_without_filters_covers_all_requested_files(self):
        self.start(files={"b.txt": "ok", "a.txt": "ok"})
        doc = self.gates("b.txt", "a.txt", code=0)
        self.assertEqual({"no-bad": ["a.txt", "b.txt"], "no-worse": ["a.txt", "b.txt"]}, doc["coverage"])

    def test_the_asked_lines_are_checked_and_both_reports_hold_what_was_found(self):
        self.start(files={"Assets/Foo.cs": "BAD\nok\nBAD\nok\n"})
        doc = self.gates("Assets/Foo.cs:2-4", code=10)
        self.assertEqual("violations", doc["result"])
        self.assertEqual([{"validator": "no-bad", "path": "Assets/Foo.cs", "line": 3, "kind": "word", "grade": "B",
                           "why": "holds BAD"}], doc["violations"])
        self.assertEqual(["no-bad", "no-worse"], doc["validators"])
        text = (self.out / "report.md").read_text(encoding="utf-8")
        for part in ("Assets/Foo.cs:3", "holds BAD", "no-bad", "no-worse", "Assets/Foo.cs:2-4"):
            self.assertIn(part, text)

    def test_the_command_prints_where_the_reports_are(self):
        self.start(files={"a.txt": "ok\n"})
        r = self.p.run("gates", "run", "a.txt")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        places = dict(line.split(": ", 1) for line in r.stdout.splitlines())
        self.assertIn("# Gates: clean", Path(places["report"]).read_text(encoding="utf-8"))
        self.assertEqual("clean", json.loads(Path(places["json"]).read_text(encoding="utf-8"))["result"])
        self.assertEqual("", self.p.git("status", "--porcelain"))

    def test_an_old_run_of_the_clone_is_removed_and_a_recent_one_kept(self):
        self.start(files={"a.txt": "ok\n"})
        self.assertEqual(0, self.p.run("gates", "run", "a.txt").returncode)
        runs = self.p.root / ".git" / "echo" / "data" / "gates" / "runs"
        recent = next(d for d in runs.iterdir() if d.is_dir())
        old = runs / "old"
        old.mkdir()
        (old / "report.md").write_text("old", encoding="utf-8")
        os.utime(old, (time.time() - 31 * 86400,) * 2)
        self.assertEqual(0, self.p.run("gates", "run", "a.txt").returncode)
        self.assertFalse(old.exists())
        self.assertTrue((recent / "report.json").is_file())

    def test_an_earlier_report_never_stands_for_a_run_that_made_none(self):
        self.start(kinds=(OTHER_KIND,), files={"a.txt": "ok\n", "answer.py":
                   "def answer(p):\n    return {'validators': ['g'], 'violations': [], 'unchecked': []}\n"})
        self.gates("a.txt", code=0)
        self.p.write("answer.py", "def answer(p):\n    return {'validators': [], 'violations': [], 'unchecked': []}\n")
        r = self.p.run("gates", "run", "a.txt", "--out", str(self.out))
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("no gate is installed", r.stderr)
        self.assertFalse((self.out / "report.json").exists())

    def test_output_inside_the_project_does_not_feed_the_next_run(self):
        self.start(files={"a.txt": "ok"})
        self.out = self.p.root / "artifacts"
        self.gates("a.txt", code=0)
        self.p.write("artifacts/keep.txt", "ok")
        doc = self.gates("--changed-from", "HEAD", code=0)
        self.assertEqual([{"path": "artifacts/keep.txt", "ranges": None}], doc["entries"])
        doc = self.gates("--all", code=10)
        self.assertEqual(["artifacts/keep.txt"], [e["path"] for e in doc["entries"] if e["path"].startswith("artifacts/")])
        logs = list(self.out.glob(".gates-runs/run-*/local.words/payload.json"))
        self.assertEqual(3, len(logs))
        for log in logs:
            files = json.loads(log.read_text(encoding="utf-8"))["files"]
            self.assertFalse(any(f.startswith("artifacts/.gates-runs/") for f in files))

    def test_project_documents_and_edited_reports_are_preserved(self):
        self.start(files={"report.md": "original", "report.json": "{}"})
        r = self.p.run("gates", "run", "report.md", "--out", ".")
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertEqual("original", (self.p.root / "report.md").read_text())
        self.assertEqual("{}", (self.p.root / "report.json").read_text())
        self.gates("report.md", code=0)
        (self.out / "report.json").write_text("edited")
        r = self.p.run("gates", "run", "report.md", "--out", str(self.out))
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertEqual("edited", (self.out / "report.json").read_text())
        self.assertTrue((self.out / "report.md").exists())

    def test_a_second_process_cannot_write_into_an_active_output_folder(self):
        self.start(kinds=(OTHER_KIND,), files={"a.txt": "ok", "_echo/local/src/other.py": """
from pathlib import Path

def run(api, payload):
    if payload["only"] is None:
        folder = Path(payload["out"]).parents[2]
        r = api.run("gates", "run", ["a.txt", "--out", str(folder), "--only", "mine"],
                    capture_output=True, text=True, timeout=10)
        assert r.returncode == 1 and "cannot lock" in r.stderr, r
    return dict(validators=["mine"], violations=[], unchecked=[])
"""})
        doc = self.gates("a.txt", code=0)
        self.assertIsNone(doc["only"])
        self.assertNotIn("Only:", (self.out / "report.md").read_text())

    def test_removing_the_last_kind_clears_the_previous_report(self):
        self.start(files={"a.txt": "ok"})
        self.gates("a.txt", code=0)
        local = self.p.local_doc()
        del local["contrib"]
        self.p.write("_echo/local/unit.json", json.dumps(local))
        r = self.p.run("gates", "run", "a.txt", "--out", str(self.out))
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("no gate is installed", r.stderr)
        for name in ("report.md", "report.json"):
            self.assertFalse((self.out / name).exists())

    def test_a_unit_above_gets_the_result_as_data(self):
        self.start(files={"a.txt": "BAD WORSE\n"})
        r = self.p.run("local", "call", "a.txt:1-1")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        doc = json.loads(r.stdout)
        self.assertEqual([("no-bad", 1)], [(v["validator"], v["line"]) for v in doc["violations"]])
        written = json.loads(Path(doc["json"]).read_text(encoding="utf-8"))
        self.assertEqual(written, {k: v for k, v in doc.items() if k not in ("report", "json")})


class InputTest(GatesCase):
    def test_empty_argument_does_not_select_the_current_folder(self):
        self.start(files={"a.txt": "ok", "other.txt": "BAD"})
        doc = self.gates("", "a.txt", code=11)
        self.assertEqual([{"path": "a.txt", "ranges": None}], doc["entries"])
        self.assertEqual([""], [u["path"] for u in doc["unchecked"]])

    def test_path_objects_in_the_exported_api(self):
        self.start(files={"a.txt": "BAD", "_echo/local/src/caller.py": """
import json
from pathlib import Path
from echo_ext.gates import gates

def run(api, argv):
    print(json.dumps(gates.run(api, [Path("a.txt")], lists=[Path("missing.txt")])))
"""})
        r = self.p.run("local", "call")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        doc = json.loads(r.stdout)
        self.assertEqual(11, doc["exit"])
        self.assertEqual(["missing.txt"], [u["path"] for u in doc["unchecked"]])
        self.assertEqual(["a.txt"], [v["path"] for v in doc["violations"]])

    def test_ranges_folders_and_lists_are_one_selection(self):
        ten = "ok\n" * 10
        self.start(files={"a.txt": ten, "b.txt": ten, "src/c.txt": ten, "src/deep/d.txt": ten, "srcs/e.txt": ten})
        self.assertEqual({"a.txt": [[1, 6], [9, 9]]}, self.asked("a.txt:4-6", "a.txt:1-3,9-9"))
        self.assertEqual({"a.txt": [[8, 10]]}, self.asked("a.txt:8-500"))
        self.assertEqual({"a.txt": None, "b.txt": [[2, 3]]}, self.asked("a.txt:1-2", "a.txt", "b.txt:2-3", "a.txt:5-6"))
        self.assertEqual({"src/c.txt": None, "src/deep/d.txt": None}, self.asked("src"))
        listed = self.p.tmp / "list.txt"
        listed.write_bytes(b"\xef\xbb\xbfa.txt:1-2\r\n\r\nsrc/deep/\r\n")
        self.assertEqual({"a.txt": [[1, 2]], "src/deep/d.txt": None, "b.txt": None},
                         self.asked("b.txt", "--list", str(listed)))
        self.assertEqual({"b.txt": [[1, 1]]}, self.asked("--list", "-", input="b.txt:1-1\n"))
        self.assertEqual({"src/c.txt": None, "a.txt": None},
                         self.asked("c.txt", "../a.txt", cwd=self.p.root / "src"))
        self.assertEqual({"a.txt": [[2, 2]]}, self.asked(f"{self.p.root / 'a.txt'}:2-2"))

    def test_a_full_path_with_spaces_and_cyrillic_is_read_the_same_from_everywhere(self):
        name = "данные/ввод данных.txt"
        self.start(files={name: "ok\n" * 9})
        line = f"{self.p.root / name}:1-2,4-5"  # on Windows it starts with a drive letter and its colon
        listed = self.p.tmp / "список файлов.txt"
        listed.write_text(f"{line}\n{name}:8-8\n", encoding="utf-8")
        self.assertEqual({name: [[1, 2], [4, 5]]}, self.asked(line))
        self.assertEqual({name: [[1, 2], [4, 5], [8, 8]]}, self.asked("--list", str(listed)))
        self.assertEqual({name: [[1, 2], [4, 5], [8, 8]]},
                         self.asked("--list", "-", input=listed.read_text(encoding="utf-8")))

    def test_all_is_every_project_file_whatever_its_name(self):
        names = {"two words.txt", "данные/ввод данных.txt", "new файл.txt"}
        self.start(files={n: "ok\n" for n in names} | {".gitignore": "ignored.txt\n", "gone.txt": "ok\n"})
        self.p.git("config", "core.quotePath", "true")
        self.p.write("ещё один.txt", "ok\n")
        self.p.write("ignored.txt", "ok\n")
        (self.p.root / "gone.txt").unlink()
        # The project's own gate source contains both forbidden words.
        doc = self.gates("--all", code=10)
        self.assertCountEqual([("_echo/local/src/words.py", g) for g in ("no-bad", "no-worse")],
                              [(v["path"], v["validator"]) for v in doc["violations"]])
        got = {e["path"] for e in doc["entries"]}
        self.assertLessEqual(names | {"ещё один.txt", ".gitignore"}, set(got))
        self.assertTrue({"ignored.txt", "gone.txt"}.isdisjoint(got))
        self.assertEqual(set(got), set(self.given()["files"]))
        self.assertEqual({"данные/ввод данных.txt": [[1, 1]]}, self.asked("данные/ввод данных.txt:1-1"))

    def test_changed_from_is_what_differs_since_the_shared_commit(self):
        self.start(files={"same.txt": "ok\n", "edited.txt": "ok\n", "gone.txt": "ok\n", "moved.txt": "long text\n" * 9})
        self.p.git("checkout", "-q", "-b", "work")
        self.p.write("два слова.txt", "ok\n")
        self.p.git("mv", "moved.txt", "renamed.txt")
        self.p.git("rm", "-q", "gone.txt")
        self.p.git("add", "-A")
        self.p.git("commit", "-qm", "work")
        self.p.git("checkout", "-q", "main")
        self.p.write("theirs.txt", "ok\n")
        self.p.git("add", "-A")
        self.p.git("commit", "-qm", "main goes on")
        self.p.git("checkout", "-q", "work")
        self.p.write("edited.txt", "changed\n")
        self.p.write("new.txt", "ok\n")
        self.assertEqual({"два слова.txt", "renamed.txt", "edited.txt", "new.txt"},
                         set(self.asked("--changed-from", "main")))

    def test_nothing_changed_is_clean(self):
        self.start(files={"a.txt": "BAD\n"})
        self.assertEqual({}, self.asked("--changed-from", "HEAD", code=0))

    def test_nothing_asked_is_a_usage_error(self):
        self.start()
        self.assertEqual(2, self.p.run("gates", "run").returncode)

    @unittest.skipUnless(os.name == "posix", "a name with a colon")
    def test_a_name_with_a_colon_is_the_file_when_there_is_one(self):
        self.start(files={"a.txt:1-2": "ok\n", "b:c.txt": "ok\nok\n", "a.txt": "ok\nok\nok\n"})
        self.assertEqual({"a.txt:1-2": None, "b:c.txt": [[2, 2]], "a.txt": [[1, 3]]},
                         self.asked("a.txt:1-2", "b:c.txt:2-2", "a.txt:1-3"))

    @unittest.skipUnless(os.name == "posix", "a name that is not UTF-8")
    def test_a_name_that_is_not_utf8_is_incomplete_only_when_asked(self):
        self.start(files={"a.txt": "ok\n"})
        with open(os.fsencode(self.p.root) + b"/\xff.txt", "wb") as f:
            f.write(b"ok\n")
        self.assertEqual({"a.txt": None}, self.asked("a.txt"))
        self.assertIn("a.txt", self.asked("--all", code=11))

    @unittest.skipUnless(os.name == "nt", "a file system without case, paths with a backslash")
    def test_windows_spelling_finds_the_file_git_knows(self):
        self.start(files={"Assets/Foo.cs": "ok\nok\n"})
        self.assertEqual({"Assets/Foo.cs": [[1, 2]]}, self.asked("assets\\foo.cs:1-2"))
        self.assertEqual({"Assets/Foo.cs": None}, self.asked("ASSETS"))
        listed = self.p.tmp / "list.txt"
        listed.write_bytes("Assets\\Foo.cs:2-2\r\n".encode("utf-16"))
        self.assertEqual({"Assets/Foo.cs": [[2, 2]]}, self.asked("--list", str(listed)))


class IncompleteTest(GatesCase):
    def test_list_file_with_trailing_separator_is_unreadable(self):
        self.start(files={"paths.txt": "clean.txt\n", "clean.txt": "ok", "other.txt": "BAD"})
        for sep in ("/", "\\") if os.name == "nt" else ("/",):
            with self.subTest(separator=sep):
                name = "paths.txt" + sep
                doc = self.gates("other.txt", "--list", name, code=11)
                self.assertEqual([{"path": "other.txt", "ranges": None}], doc["entries"])
                self.assertEqual([name], [u["path"] for u in doc["unchecked"]])
                self.assertIn("list cannot be read", doc["unchecked"][0]["why"])
                self.assertEqual(["other.txt"], [v["path"] for v in doc["violations"]])

    @unittest.skipUnless(os.name == "posix", "POSIX walks each directory before resolving ..")
    def test_dot_components_must_traverse_real_directories(self):
        self.start(files={"src/a.txt": "ok", "src/sub/b.txt": "ok", "a.txt": "BAD"})
        (self.p.root / "link").symlink_to("src/sub", target_is_directory=True)
        wrong = ["src/a.txt/.", "src/a.txt/..", "missing/../src/a.txt", "missing/../src/a.txt:1-1"]
        doc = self.gates(*wrong, "link/../a.txt:1-1", code=11)
        self.assertEqual(wrong, [u["path"] for u in doc["unchecked"]])
        self.assertEqual([{"path": "src/a.txt", "ranges": [[1, 1]]}], doc["entries"])
        self.assertEqual([], doc["violations"])

    def test_a_trailing_separator_requires_a_folder_even_before_a_range(self):
        self.start(files={"a.txt": "ok", "src/b.txt": "BAD"})
        for sep in ("/", "\\") if os.name == "nt" else ("/",):
            with self.subTest(separator=sep):
                wrong = ["a.txt" + sep, "a.txt" + sep + ":1-1"]
                doc = self.gates(*wrong, "src" + sep, code=11)
                self.assertEqual([{"path": "src/b.txt", "ranges": None}], doc["entries"])
                self.assertEqual(wrong, [u["path"] for u in doc["unchecked"]])
                self.assertEqual(["src/b.txt"], [v["path"] for v in doc["violations"]])

    def test_exit_zero_during_handler_import_still_produces_an_incomplete_report(self):
        self.start(kinds=(WORDS_KIND, {**OTHER_KIND, "after": ["local:words"]}), files={
            "a.txt": "BAD", "_echo/local/src/other.py": "import sys\nsys.exit(0)\n" + OTHER})
        doc = self.gates("a.txt", code=11)
        self.assertIn("SystemExit", doc["unchecked"][0]["why"])
        self.assertEqual(["local:other"], [u["by"] for u in doc["unchecked"]])
        self.assertEqual(["no-bad"], [v["validator"] for v in doc["violations"]])
        text = (self.out / "report.md").read_text(encoding="utf-8")
        self.assertIn("SystemExit", text)
        self.assertIn("(no-bad): holds BAD", text)

    def test_what_cannot_be_checked_wins_over_the_violations_and_both_are_listed(self):
        self.start(files={"bad.txt": "BAD\n", ".gitignore": "ignored.txt\n"})
        self.p.write("ignored.txt", "BAD\n")
        (self.p.root / "empty").mkdir()
        wrong = ["missing.txt", "missing.txt:1-2", "ignored.txt", "empty", "bad.txt:7-9", "bad.txt:3-1", "bad.txt:0-1",
                 "_echo:1-2", str(self.p.tmp / "home")]
        doc = self.gates("bad.txt", *wrong, "--list", "no-list.txt", code=11)
        self.assertEqual("incomplete", doc["result"])
        self.assertEqual(["bad.txt"], [v["path"] for v in doc["violations"]])
        self.assertCountEqual([*wrong, "no-list.txt"], [u["path"] for u in doc["unchecked"]])
        text = (self.out / "report.md").read_text(encoding="utf-8")
        for part in (*wrong, "holds BAD"):
            self.assertIn(part, text)

    def test_a_missing_path_is_incomplete_when_nothing_else_is_wrong_or_asked(self):
        self.start(files={"a.txt": "ok\n"})
        for asked in (["missing.txt"], ["missing.txt:1-2"], ["missing/"], ["a.txt", "missing.txt"],
                      ["--changed-from", "HEAD", "missing.txt"]):
            with self.subTest(asked):
                self.out = self.p.tmp / f"out{time.monotonic_ns()}"
                doc = self.gates(*asked, code=11)
                self.assertEqual(([], 1), (doc["violations"], len(doc["unchecked"])))

    def test_git_failures_are_incomplete(self):
        self.start(files={"bad.txt": "BAD\n"})
        for base in ("no-such-base", "", "--all"):
            doc = self.gates("bad.txt", f"--changed-from={base}", code=11)
            self.assertEqual(1, len(doc["violations"]))
            self.assertIn(f"what changed from {base!r} is unknown", doc["unchecked"][0]["why"])
        (self.p.root / ".git" / "index").write_bytes(b"broken")
        doc = self.gates("bad.txt", code=11)
        self.assertEqual([], doc["entries"])
        self.assertIn("ls-files", doc["unchecked"][0]["why"])

    def test_a_malformed_process_reply_is_discarded_as_a_whole(self):
        self.start(kinds=({**OTHER_KIND, "exec": "process"}, WORDS_KIND), files={"bad.txt": "BAD"})
        for body in ("return {}", "import sys; sys.exit(0)",
                     "return dict(validators=['g'], violations=[], unchecked=[{'why': 3}])",
                     "return dict(validators=['g'], violations=[dict(validator='g', path='bad.txt', "
                     "line=False, kind='K', grade='A', why='bad')], unchecked=[])"):
            with self.subTest(body):
                self.p.write("answer.py", f"def answer(p):\n    {body}\n")
                doc = self.gates("bad.txt", code=11)
                self.assertEqual(["no-bad", "no-worse"], doc["validators"])
                self.assertEqual(["no-bad"], [v["validator"] for v in doc["violations"]])
                self.assertEqual(["local:other"], [u["by"] for u in doc["unchecked"]])

    def test_a_failing_kind_stops_no_other(self):
        self.start(kinds=(OTHER_KIND, WORDS_KIND), files={"bad.txt": "BAD\n"})
        for body, why in (("raise ValueError('boom')", "ValueError: boom"),
                          ("import sys; sys.exit(0)", "SystemExit"),
                          ("p['entries'].clear(); p['files'].clear(); return {}", "missing 'validators'"),
                          ("return {'validators': ['g'], 'violations': [], "
                           "'unchecked': [{'why': 'no compiler', 'path': 'bad.txt', 'validator': 'g'}]}", "no compiler")):
            with self.subTest(body):
                self.out = self.p.tmp / f"out{time.monotonic_ns()}"
                self.p.write("answer.py", f"def answer(p):\n    {body}\n")
                doc = self.gates("bad.txt", code=11)
                self.assertEqual(["no-bad"], [v["validator"] for v in doc["violations"]])
                self.assertEqual(["local:other"], [u["by"] for u in doc["unchecked"]])
                self.assertIn(why, doc["unchecked"][0]["why"])


class GateChoiceTest(GatesCase):
    def test_no_gate_installed_is_an_error(self):
        self.start(kinds=(), files={"a.txt": "ok\n"})
        r = self.p.run("gates", "run", "a.txt")
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("no gate is installed", r.stderr)

    def test_empty_input_still_checks_the_installed_names(self):
        self.start(kinds=(OTHER_KIND,), files={"answer.py":
                   "def answer(p):\n    assert not p['entries'] and p['only'] is None\n"
                   "    return dict(validators=['g'], violations=[], unchecked=[])\n"})
        doc = self.gates("--changed-from", "HEAD", "--only", "typo", code=11)
        self.assertEqual(["typo"], [u["validator"] for u in doc["unchecked"]])
        self.p.write("answer.py", "def answer(p):\n    return dict(validators=[], violations=[], unchecked=[])\n")
        r = self.p.run("gates", "run", "--list", "-", input="")
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("no gate is installed", r.stderr)

    def test_only_runs_the_named_gates_and_an_unknown_name_is_incomplete(self):
        self.start(files={"a.txt": "BAD WORSE\n"})
        self.assertEqual(["no-worse"], [v["validator"] for v in self.gates("a.txt", "--only", "no-worse", code=10)["violations"]])
        self.out = self.p.tmp / "second"
        doc = self.gates("--only", "no-worse", "no-wrose", "--", "a.txt", code=11)
        self.assertEqual(["no-worse"], doc["validators"])
        self.assertEqual(["no-wrose"], [u["validator"] for u in doc["unchecked"]])

    def test_what_two_kinds_of_gate_find_on_one_line_both_stays(self):
        self.start(kinds=(WORDS_KIND, OTHER_KIND), files={"a.txt": "BAD\n", "answer.py":
                   "def answer(p):\n    return {'validators': ['mine'], 'unchecked': [], 'violations': [{'validator': 'mine', "
                   "'path': 'a.txt', 'line': 1, 'kind': 'word', 'grade': 'B', 'why': 'also bad'}]}\n"})
        doc = self.gates("a.txt:1-1", code=10)
        self.assertCountEqual([("no-bad", 1), ("mine", 1)], [(v["validator"], v["line"]) for v in doc["violations"]])

    def test_equal_violations_are_one_and_different_ones_on_a_line_stay(self):
        def found(validator, kind, grade, line, why):
            place = "" if line is None else f"'line': {line}, "
            return (f"{{'validator': '{validator}', 'path': 'a.txt', {place}'kind': '{kind}', 'grade': '{grade}', "
                    f"'why': '{why}'}}")
        rows = [found("x", "K", "B", 1, "first"), found("x", "K", "A", 1, "graver"), found("x", "K", "C", 1, "lighter"),
                found("x", "L", "B", 1, "other kind"), found("y", "K", "B", 1, "other gate"),
                found("x", "K", "B", 2, "other line"), found("x", "K", "B", None, "whole file")]
        self.start(kinds=(OTHER_KIND,), files={"a.txt": "ok\nok\n", "answer.py":
                   f"def answer(p):\n    return {{'validators': ['x', 'y'], 'unchecked': [], 'violations': [{', '.join(rows)}]}}\n"})
        got = self.gates("a.txt", code=10)["violations"]
        self.assertEqual("graver", got[0]["why"])
        self.assertCountEqual(["graver", "other kind", "other gate", "other line", "whole file"], [v["why"] for v in got])
