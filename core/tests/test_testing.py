"""echo test: one runner for the plain command and the tests:adapters faces (--list, --run) over a small source tree
(the core under test + a bundle with a passing, a failing and a broken test module + a bundle that requires it)."""
import io
import json
import shutil
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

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

    def jobs(self, cores: int | None, slots: None | int | str = None) -> int:
        env = {testing.SLOTS_ENV: str(slots)} if slots is not None else {}
        with mock.patch.object(testing.os, "cpu_count", return_value=cores), \
                mock.patch.dict(testing.os.environ, env):
            if slots is None:
                testing.os.environ.pop(testing.SLOTS_ENV, None)
            return testing.jobs()

    def test_jobs_share_the_cores_over_the_slots_a_run_is_split_over(self):
        for cores, slots, want in ((16, None, 16), (16, 0, 16), (16, 4, 3), (64, None, 16), (64, 4, 12),
                                   (2, 4, 1), (None, 1, 2), (16, "bad", 16)):
            with self.subTest(cores=cores, slots=slots):
                self.assertEqual(self.jobs(cores, slots), want)

    def test_a_run_sizes_its_processes_by_the_machine_and_borrowed_slots(self):
        groups = [f"a/test_x.G{i}.test_1" for i in range(5)]
        seen = []

        class FakePool:
            def __init__(self, max_workers=0, **kwargs):
                seen.append(max_workers)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def map(self, fn, items):
                return [fn(item) for item in items]

        tree = object.__new__(testing.Tree)
        tree.found = {"a": object()}
        tree.run_part = lambda unit, ids: ({f"{unit}/{i}": {"result": "passed"} for i in ids}, "", {})
        for slots, cores, want in ((None, 16, 5), (4, 16, 3), (4, 2, 1)):
            seen.clear()
            env = {testing.SLOTS_ENV: str(slots)} if slots is not None else {}
            with mock.patch.object(testing, "ThreadPoolExecutor", FakePool), \
                    mock.patch.object(testing.os, "cpu_count", return_value=cores), \
                    mock.patch.dict(testing.os.environ, env):
                if slots is None:
                    testing.os.environ.pop(testing.SLOTS_ENV, None)
                results, _, _ = tree.run(groups)
            self.assertEqual((seen, len(results)), ([want], len(groups)), (slots, cores))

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
