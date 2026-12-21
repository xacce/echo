"""echo test: one runner for the plain command and the tests:adapters faces (--list, --run) over a small source tree
(the core under test + a bundle with a passing, a failing and a broken test module + a bundle that requires it)."""
import io
import json
import shutil
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

from echo import testing, trees
from echo.errors import EchoError
from echo.host import common_dir, remove_tree
from echo.testkit import TestCase, under_test

GOOD = "import unittest\n\nclass Good(unittest.TestCase):\n    def test_one(self):\n        pass\n\n" \
       "    def test_two(self):\n        pass\n"
BAD = "import unittest\n\nclass Bad(unittest.TestCase):\n    def test_fails(self):\n        self.fail('no')\n\n" \
      "    def test_passes(self):\n        pass\n"


def unit(name, requires=()):
    return json.dumps({"name": name, "description": f"{name}.", "api": 1, "requires": {r: ">=1" for r in requires}})


class TestingTests(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="echo-testing-"))
        self.addCleanup(remove_tree, self.tmp)
        self.p = p = self.project(units=[])
        doc, builds = under_test()
        core = trees.installed("core", doc["core"], [builds])
        shutil.copytree(core.path / "py" / "echo", p.root / "core" / "src")
        shutil.copyfile(core.path / "unit.json", p.root / "core" / "unit.json")
        p.write("bundles/a/unit.json", unit("a"))
        p.write("bundles/a/tests/test_good.py", GOOD)
        p.write("bundles/b/unit.json", unit("b", ["a"]))
        p.write("bundles/b/tests/test_bad.py", BAD)
        p.write("bundles/b/tests/test_broken.py", "import no_such_module\n")
        p.write("bundles/c/unit.json", unit("c"))

    def face(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = testing.run_tree(self.p.root, common_dir(self.p.root), list(argv))
        return code, out.getvalue()

    def test_list_names_each_test_by_its_unit_with_its_group(self):
        code, out = self.face("--list", "a")
        self.assertEqual(code, 0)
        got = {t["id"]: t for t in json.loads(out)}
        self.assertEqual(sorted(got), ["a/alone", "a/test_good.Good.test_one", "a/test_good.Good.test_two",
                                       "b/alone", "b/test_bad.Bad.test_fails", "b/test_bad.Bad.test_passes",
                                       "b/test_broken"])  # b requires a; c does not
        self.assertEqual(got["a/test_good.Good.test_one"]["file"], "bundles/a/tests/test_good.py")
        self.assertEqual(got["a/test_good.Good.test_one"]["group"], "a/test_good.Good")
        self.assertEqual(got["a/alone"]["file"], "bundles/a/unit.json")
        self.assertNotIn("group", got["a/alone"])
        self.assertEqual(len(json.loads(self.face("--list")[1])), 9)  # every unit, core's alone included
        with self.assertRaisesRegex(EchoError, "no unit zz"):
            self.face("--list", "zz")

    def test_discovery_failures_are_marked_incomplete_but_ordinary_skips_are_complete(self):
        self.p.write("bundles/b/tests/test_skipmod.py", "import unittest\nraise unittest.SkipTest('optional dep')\n")
        self.p.write("bundles/b/tests/test_skip_method.py",
                     "import unittest\n\nclass S(unittest.TestCase):\n    @unittest.skip('later')\n"
                     "    def test_skipped(self): pass\n")
        code, out = self.face("--list", "b")
        self.assertEqual(code, 0)
        got = {t["id"]: t for t in json.loads(out)}
        self.assertEqual(got["b/test_broken"]["incomplete"], "module did not import")
        skip = got["b/unittest.loader.ModuleSkipped.test_skipmod"]
        self.assertEqual(skip["incomplete"], "module skipped at import")
        self.assertNotIn("incomplete", got["b/test_skip_method.S.test_skipped"])
        code, out = self.face("b")
        self.assertEqual(code, 1)
        self.assertIn("  b/test_broken", out)

    def test_run_writes_the_adapters_report(self):
        ids = ["b/test_bad.Bad.test_passes", "a/alone", "b/test_bad.Bad.test_fails", "b/test_broken",
               "a/test_good.Good.test_one"]
        (self.tmp / "ids").write_text("\n".join(ids), encoding="utf-8")
        code, out = self.face("--run", str(self.tmp / "ids"), str(self.tmp / "report.json"))
        self.assertEqual(code, 0)
        report = json.loads((self.tmp / "report.json").read_text(encoding="utf-8"))
        self.assertEqual([k for k in report if not k.startswith("$")], ids)
        self.assertEqual({i: report[i]["result"] for i in ids},
                         {"b/test_bad.Bad.test_passes": "passed", "a/alone": "passed",
                          "b/test_bad.Bad.test_fails": "failed", "b/test_broken": "failed",
                          "a/test_good.Good.test_one": "passed"})
        self.assertIs(report["$ordered"], True)
        self.assertEqual(sorted(report["$groups"]), ["a/test_good.Good", "b/test_bad.Bad", "b/test_broken"])
        self.assertIn("no_such_module", out)
        self.assertIn("AssertionError: no", out)
        with self.assertRaisesRegex(EchoError, "no test a"):
            (self.tmp / "ids").write_text("a\n", encoding="utf-8")
            self.face("--run", str(self.tmp / "ids"), str(self.tmp / "report.json"))

    def test_the_command_runs_the_same_tests_and_fails_on_one(self):
        code, out = self.face("a")
        self.assertEqual(code, 1)
        self.assertIn("a: 3 test(s), OK", out)
        self.assertIn("b: 4 test(s), FAILED 2", out)
        self.assertIn("  b/test_bad.Bad.test_fails", out)
        self.assertIn("  b/test_broken", out)
        code, out = self.face("c")
        self.assertEqual((code, out.strip().splitlines()[-1]), (0, "test: 1 unit(s) ok"))
