"""analysis: records validated and merged, code split into units, profiles of the set, the PR gate on pr:before."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from echo.host import remove_tree
from echo.testkit import stand_registry, STAND_COMMANDS, STAND_PY, TestCase, module

analysis = module("analysis.analysis")

UNIT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((UNIT / "analysis-profiles" / "defensive-checks.json").read_text(encoding="utf-8"))
CODE = "int Parse(string s)\n{\n    if (s == null) return -1;\n    if (s.Length == 0) return -1;\n    return 1;\n}\n"
BLOCKED = CODE.replace("return 1;", "if (s == \"x\") return -1;\n    return 1;")

# The agent (backend script): finds OUT in its input, reports every line of OWN containing `return -1` as a problem.
FAKE_AGENT = r"""import json, os, re, sys, time
text = sys.stdin.read()
if os.environ.get("FAKE_HANG"):
    open(os.environ["FAKE_HANG"], "a").write("x")
    time.sleep(60)
out = re.search(r"^OUT: (.+)$", text, re.M)[1].strip()
flaky = os.environ.get("FAKE_FLAKY")
if flaky and not os.path.exists(flaky):
    open(flaky, "w").close()
    open(out, "w").write('{"type": "problem", "class": "X"}')
    sys.exit(0)
own = re.findall(r"^- (.+)$", text.split("OWN:")[-1].split("OUT: ")[0], re.M)
with open(out, "w", encoding="utf-8") as h:
    n = 0
    for rel in own:
        for i, line in enumerate(open(rel, encoding="utf-8").read().split("\n"), 1):
            if "return -1" in line:
                n += 1
                h.write(json.dumps({"type": "problem", "grade": "A", "kind": "SILENT-RETURN", "path": rel,
                    "line": i, "check": line.strip(), "source": "external input", "reachable": "Parse",
                    "why": "the caller cannot tell an empty string from null"}) + "\n")
    h.write(json.dumps({"type": "summary", "candidates": n, "problems": n, "keep": 0, "normal": 0,
                        "findings": 0}) + "\n")
"""
FAKE_GH = """import sys
if sys.argv[1:3] == ["pr", "view"]:
    print("no pull requests found", file=sys.stderr); sys.exit(1)
print("https://example.test/pr/1")
"""


def problem(**kw):
    r = {"type": "problem", "grade": "A", "kind": "SILENT-RETURN", "path": "src/a.cs", "line": 3,
         "check": "if (s == null) return -1;", "source": "external input", "reachable": "Parse",
         "why": "null and other failures look the same"}
    r.update(kw)
    return r


SUMMARY = {"type": "summary", "candidates": 1, "problems": 1, "keep": 0, "normal": 0, "findings": 0}


def jsonl(*recs) -> str:
    return "".join(json.dumps(r) + "\n" for r in recs)


class Tmp(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="echo-analysis-"))
        self.addCleanup(remove_tree, self.root)


class MergeTest(Tmp):
    def setUp(self):
        super().setUp()
        (self.root / "src").mkdir()
        (self.root / "src" / "a.cs").write_text(CODE, encoding="utf-8")

    def merge(self, *recs):
        inp = self.root / "u@m.jsonl"
        inp.write_text(jsonl(*recs, SUMMARY), encoding="utf-8")
        return analysis.merge(self.root, SCHEMA, [inp])

    def test_valid_problem_is_kept(self):
        m = self.merge(problem())
        self.assertEqual(([], []), (m["rejected"], m["errors"]))
        self.assertEqual(1, len(m["problems"]))

    def test_invalid_records_are_rejected(self):
        cases = {"recommendation": problem(why="you should throw here"),
                 "check text not found": problem(check="if (x) throw;"),
                 "extra fields": problem(fix="throw"),
                 "bad kind": problem(kind="STYLE"),
                 "requires returns": problem(kind="AMBIGUOUS-FAILURE"),
                 "at least 2": problem(kind="AMBIGUOUS-FAILURE", returns=[3]),
                 "missing fields": problem(why="")}
        for err, rec in cases.items():
            with self.subTest(err):
                m = self.merge(rec)
                self.assertEqual([], m["problems"])
                self.assertIn(err, m["rejected"][0][2])

    def test_not_json_and_missing_summary(self):
        inp = self.root / "u@m.jsonl"
        inp.write_text("garbage\n", encoding="utf-8")
        m = analysis.merge(self.root, SCHEMA, [inp, self.root / "none.jsonl"])
        self.assertEqual("not JSON", m["rejected"][0][2])
        self.assertEqual(["u@m: no summary record", "none: no output file"], m["errors"])

    def test_ambiguous_failure_with_returns(self):
        m = self.merge(problem(kind="AMBIGUOUS-FAILURE", line=1, check="int Parse(string s)", returns=[3, 4]))
        self.assertEqual(1, len(m["problems"]), m["rejected"])

    def test_models_unite_and_higher_grade_wins(self):
        a, b = self.root / "u@a.jsonl", self.root / "u@b.jsonl"
        a.write_text(jsonl(problem(grade="C", kind="DEFAULT-VALUE"), SUMMARY), encoding="utf-8")
        b.write_text(jsonl(problem(), problem(line=4, check="if (s.Length == 0)"), SUMMARY), encoding="utf-8")
        m = analysis.merge(self.root, SCHEMA, [a, b])
        self.assertEqual([("A", 3), ("A", 4)], [(p["grade"], p["line"]) for p in m["problems"]])

    def test_path_outside_own_is_rejected(self):
        inp = self.root / "u@m.jsonl"
        inp.write_text(jsonl(problem(), SUMMARY), encoding="utf-8")
        m = analysis.merge(self.root, SCHEMA, [inp], {"u@m": {"src/b.cs"}})
        self.assertIn("not in OWN", m["rejected"][0][2])


class SplitTest(Tmp):
    def test_module_chunk_and_pack(self):
        root = self.root
        for d in ("big", "small1", "small2"):
            (root / d).mkdir()
            (root / d / "package.json").write_text("{}", encoding="utf-8")
        for i in range(3):
            (root / "big" / f"f{i}.js").write_text("x\n" * 59, encoding="utf-8")
        (root / "small1" / "a.js").write_text("x\n" * 9, encoding="utf-8")
        (root / "small2" / "b.js").write_text("x\n" * 9, encoding="utf-8")
        (root / "small2" / "b.test.js").write_text("x\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        files = analysis.select(root, ["big", "small1", "small2"])
        self.assertNotIn("small2/b.test.js", files)
        units = analysis.split(root, files, 130)
        self.assertEqual([2, 3], sorted(len(u["files"]) for u in units))
        self.assertTrue(all(u["lines"] <= 130 for u in units))


class ProfileTest(TestCase):
    def test_every_kind_has_guidance(self):
        self.assertEqual(set(SCHEMA["guidance"]), set(SCHEMA["kinds"]) | {"_"})

    def test_profiles_of_the_set_and_the_project(self):
        mine = {"_echo/local/analysis-profiles/mine.md": "# mine\n",
                "_echo/local/analysis-profiles/mine.json": json.dumps({**SCHEMA, "kinds": ["X"]})}
        p = self.project(units=["analysis", "base"], local={"requires": {"analysis": ">=1"}}, files=mine)  # base: the tag code pr's knowledge uses
        r = p.run("analysis", "profiles")
        self.assertEqual(r.stdout.split(), ["defensive-checks", "mine"], r.stderr)
        self.assertEqual(analysis.find_profile(p.api("analysis"), "mine")[1]["kinds"], ["X"])
        r = p.run("check")  # the unit's areas and knowledge pass catalog's check
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_profile_name_is_one_units(self):
        twice = {"_echo/local/analysis-profiles/defensive-checks.md": "# again\n",
                 "_echo/local/analysis-profiles/defensive-checks.json": json.dumps(SCHEMA)}
        p = self.project(units=["analysis"], local={"requires": {"analysis": ">=1"}}, files=twice)
        r = p.run("analysis", "profiles")
        self.assertEqual(r.returncode, 1)
        self.assertIn("given by both analysis and local", r.stderr)
        self.assertNotIn("Traceback", r.stderr)


class GateTest(TestCase):
    """pr open on a task branch: analysis:gate on pr:before runs the configured analyses on the PR's changes."""

    def proj(self, **settings):
        tmp = Path(tempfile.mkdtemp(prefix="echo-gate-"))
        self.addCleanup(remove_tree, tmp)
        self.gh = tmp / "fake_gh.py"
        self.gh.write_text(FAKE_GH, encoding="utf-8")
        cfg = {"models": [{"model_tag": "audit"}],
               "analyses": [{"profile": "defensive-checks", "paths": ["src"], "block": ["A"]}], **settings}
        p = self.project(units=["analysis"], local={"configure": {"analysis": cfg}, "commands": STAND_COMMANDS},
                         files={"src/a.cs": CODE, "_echo/local/src/stand.py": STAND_PY,
                                "_echo/local/stand/agent.py": FAKE_AGENT})
        stand_registry(p, {"audit": "local stand agent"})
        origin = p.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        p.git("remote", "add", "origin", str(origin))
        p.git("push", "-q", "-u", "origin", "main")
        p.git("remote", "set-head", "origin", "main")
        p.git("checkout", "-q", "-b", "task/x")
        return p

    def change(self, p, text):
        p.write("src/a.cs", text)
        p.git("commit", "-q", "-am", "change")

    def open(self, p, cwd=None, **env):
        return p.run("pr", "open", "--title", "t", cwd=cwd, env={"ECHO_GH": str(self.gh), **env})

    def test_blocks_a_problem_on_a_changed_line_only(self):
        p = self.proj()
        self.change(p, BLOCKED)
        r = self.open(p)
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("analysis:gate", r.stderr)
        self.assertIn("src/a.cs:5: A SILENT-RETURN:", r.stderr)
        self.assertNotIn("src/a.cs:3:", r.stderr)
        self.assertIn("Each line is a symptom", r.stderr)
        self.assertEqual(r.stderr.count("SILENT-RETURN: The caller cannot tell"), 1)
        self.assertNotIn("DUPLICATE:", r.stderr)  # guidance only for the kinds found
        report = r.stderr.split("full report ")[1].split()[0]
        self.assertTrue(Path(report).is_file())
        self.assertIn("/echo/data/analysis/runs/", report)  # the clone's store, outside the worktree
        self.assertNotIn("x", subprocess.run(["git", "-C", str(p.tmp / "origin.git"), "branch", "--list", "task/x"],
                                             capture_output=True, text=True).stdout)  # not pushed

    def test_passes_when_the_changed_lines_are_clean(self):
        p = self.proj()
        self.change(p, CODE.replace("return 1;", "return 2;"))
        r = self.open(p)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("https://example.test/pr/1", r.stdout)

    def test_judges_the_worktree_pr_open_runs_in(self):
        p = self.proj()
        p.git("checkout", "-q", "main")
        wt = p.tmp / "wt"
        p.git("worktree", "add", "-q", "-b", "task/y", str(wt))
        (wt / "src" / "a.cs").write_text(BLOCKED, encoding="utf-8")
        subprocess.run(["git", "-C", str(wt), "commit", "-q", "-am", "change"], check=True)
        r = self.open(p, cwd=wt)
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("src/a.cs:5: A SILENT-RETURN:", r.stderr)

    def test_broken_output_runs_again(self):
        p = self.proj()
        self.change(p, BLOCKED)
        flag = p.tmp / "flaky"
        r = self.open(p, FAKE_FLAKY=str(flag))
        self.assertTrue(flag.exists())
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("src/a.cs:5: A SILENT-RETURN:", r.stderr)
        self.assertNotIn("not trusted", r.stderr)

    def test_a_timeout_refuses_and_is_not_run_again(self):
        p = self.proj(timeout=2)
        self.change(p, CODE.replace("return 1;", "return 2;"))
        starts = p.tmp / "hang"
        r = self.open(p, FAKE_HANG=str(starts))
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("run not trusted", r.stderr)
        self.assertIn("timed out", r.stderr)
        self.assertEqual("x", starts.read_text())

    def test_no_analyses_refuses_loud(self):
        p = self.proj(analyses=[])
        self.change(p, BLOCKED)
        r = self.open(p)
        self.assertEqual(1, r.returncode)
        self.assertIn("no analyses", r.stderr)

    def test_the_gate_can_be_turned_off(self):
        p = self.proj()
        unit = json.loads((p.root / "_echo/local/unit.json").read_text(encoding="utf-8"))
        p.write("_echo/local/unit.json", json.dumps({**unit, "disable": ["analysis:gate"]}))
        p.git("commit", "-q", "-am", "no gate")
        self.change(p, BLOCKED)
        r = self.open(p)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
