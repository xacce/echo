import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import make_git_dir, tags

SOURCE = Path(__file__).resolve().parent.parent
ADAPTER = SOURCE / "bundles/tests-python/files/scripts/test-adapters/python.py"
MACHINE_LOAD = SOURCE / "bundles/tests/files/scripts/machine_load.py"
spec = importlib.util.spec_from_file_location("python_adapter", ADAPTER)
python = importlib.util.module_from_spec(spec)
spec.loader.exec_module(python)

SOURCE_TEXT = '''
import unittest
from helpers import tags


@tags("cpu-high")
class Base(unittest.TestCase):
    @tags("fast")
    def test_shared(self): pass

    def helper(self): pass


class Child(Base):
    @helpers.tags("slow", "exclusive")
    async def test_own(self): pass

    test_gone = None


class Plain:
    def test_not_a_case(self): pass
'''

SAMPLE = '''import sys
import unittest


class Good(unittest.TestCase):
    def test_passes(self): pass

    def test_fails(self): self.fail("no")

    @unittest.skip("later")
    def test_skipped(self): pass


class Broken(unittest.TestCase):
    @classmethod
    def setUpClass(cls): raise RuntimeError("setup")

    def test_never(self): pass
'''


class ParseTests(unittest.TestCase):
    def test_tests_groups_and_tags(self):
        got = python.parse(SOURCE_TEXT, "tests.test_x")
        self.assertEqual(sorted((i, g, sorted(t)) for i, g, t in got), [
            ("tests.test_x.Base.test_shared", "tests.test_x.Base", ["cpu-high", "fast"]),
            ("tests.test_x.Child.test_own", "tests.test_x.Child", ["exclusive", "slow"]),
            ("tests.test_x.Child.test_shared", "tests.test_x.Child", ["cpu-high", "fast"]),
        ])

    def test_assigned_name_drops_an_inherited_test(self):
        src = "class A(T):\n    def test_a(self): pass\n\nclass B(A):\n    test_a = None\n"
        self.assertEqual([i for i, _, _ in python.parse(src, "m")], ["m.A.test_a"])


PREPARED = '''import time
import unittest


class Prepared(unittest.TestCase):
    @classmethod
    def setUpClass(cls): time.sleep(0.4)

    @classmethod
    def tearDownClass(cls): time.sleep(0.2)

    def test_a(self): pass

    def test_b(self): time.sleep(0.1)
'''

ORDERED = '''import unittest


class Ordered(unittest.TestCase):
    def setUp(self):
        with open("order.txt", "a", encoding="utf-8") as f:
            f.write(self._testMethodName[-1])

    def test_a(self): pass

    def test_b(self): pass

    def test_c(self): pass
'''


class RunTests(unittest.TestCase):
    """The adapter installed in a project: list, then a run of every test, a group per process."""

    def setUp(self):
        self.root = make_git_dir(self)
        adapters = self.root / "_echo/scripts/test-adapters"
        adapters.mkdir(parents=True)
        shutil.copy(ADAPTER, adapters / "python.py")
        shutil.copy(MACHINE_LOAD, adapters.parent / "machine_load.py")
        (self.root / "pkg").mkdir()
        (self.root / "pkg/__init__.py").write_text("", encoding="utf-8")
        (self.root / "pkg/test_sample.py").write_text(SAMPLE, encoding="utf-8")
        (self.root / "_echo/tests-python.json").write_text('{"dirs": ["pkg"]}', encoding="utf-8")

    def adapter(self, *args):
        return subprocess.run([sys.executable, "_echo/scripts/test-adapters/python.py", *args], cwd=self.root,
                              capture_output=True, text=True, encoding="utf-8")

    def test_list_and_run(self):
        listed = json.loads(self.adapter("list").stdout)
        ids = [t["id"] for t in listed]
        self.assertEqual(sorted(ids), ["pkg.test_sample.Broken.test_never", "pkg.test_sample.Good.test_fails",
                                       "pkg.test_sample.Good.test_passes", "pkg.test_sample.Good.test_skipped"])
        self.assertEqual({t["group"] for t in listed}, {"pkg.test_sample.Good", "pkg.test_sample.Broken"})
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "ids.txt").write_text("\n".join(ids), encoding="utf-8")
            r = self.adapter("run", str(Path(d) / "ids.txt"), str(Path(d) / "report.json"))
            report = json.loads((Path(d) / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIs(report.pop("$ordered"), True)  # the tests ran in the order of the ids
        groups = report.pop("$groups")  # each group's process: wall time and setup
        self.assertEqual({i: v["result"] for i, v in report.items()}, {
            "pkg.test_sample.Good.test_passes": "passed",
            "pkg.test_sample.Good.test_fails": "failed",
            "pkg.test_sample.Good.test_skipped": "skipped",
            "pkg.test_sample.Broken.test_never": "failed",
        })
        self.assertIn("setup", r.stdout)  # a failing group's output is shown
        self.assertEqual(sorted(groups), ["pkg.test_sample.Broken", "pkg.test_sample.Good"])
        self.assertTrue(all(g["seconds"] >= g["setup"] >= 0 for g in groups.values()), groups)
        if importlib.util.find_spec("psutil"):  # each test's load over its own span, for the runner's limit
            load = report["pkg.test_sample.Good.test_passes"]["load"]
            self.assertEqual(set(load), {"cpu", "own", "disk"})
            self.assertTrue(all(0 <= v <= 1 for v in load.values()), load)

    def prepared(self, **config):
        """A package of one class whose fixtures take a while (setUpClass 0.4s, tearDownClass 0.2s), as the only one."""
        (self.root / "pkg2").mkdir()
        (self.root / "pkg2/__init__.py").write_text("", encoding="utf-8")
        (self.root / "pkg2/test_prepared.py").write_text(PREPARED, encoding="utf-8")
        (self.root / "_echo/tests-python.json").write_text(json.dumps({"dirs": ["pkg2"], **config}), encoding="utf-8")

    def run_all(self) -> dict:
        ids = [t["id"] for t in json.loads(self.adapter("list").stdout)]
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "ids.txt").write_text("\n".join(ids), encoding="utf-8")
            r = self.adapter("run", str(Path(d) / "ids.txt"), str(Path(d) / "report.json"))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            report = json.loads((Path(d) / "report.json").read_text(encoding="utf-8"))
        self.assertIs(report.pop("$ordered"), True)  # with a process per test too
        return report

    def test_the_wall_time_of_a_group_holds_its_setup_apart_from_its_tests(self):
        self.prepared()
        report = self.run_all()
        group = report.pop("$groups")["pkg2.test_prepared.Prepared"]
        tests = sum(v["seconds"] for v in report.values())
        self.assertGreaterEqual(group["setup"], 0.6)  # setUpClass and tearDownClass, not the tests' 0.1s
        self.assertLess(tests, group["setup"])
        self.assertGreaterEqual(group["seconds"], group["setup"] + tests)  # the process holds both and its start
        self.assertTrue(all(set(v) - {"load"} == {"result", "seconds"} for v in report.values()), report)

    def test_a_group_runs_its_tests_in_the_order_given(self):
        (self.root / "pkg/test_order.py").write_text(ORDERED, encoding="utf-8")
        ids = [f"pkg.test_order.Ordered.test_{x}" for x in "cab"]
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "ids.txt").write_text("\n".join(ids), encoding="utf-8")
            r = self.adapter("run", str(Path(d) / "ids.txt"), str(Path(d) / "report.json"))
            report = json.loads((Path(d) / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.root / "order.txt").read_text(encoding="utf-8"), "cab")
        self.assertIs(report["$ordered"], True)  # and the report says so: the filler may call a failure order-dependent

    def test_with_a_process_per_test_no_test_has_a_group(self):
        self.prepared(isolate="test")
        listed = json.loads(self.adapter("list").stdout)
        self.assertEqual(len(listed), 2)
        self.assertTrue(all("group" not in t for t in listed), listed)
        report = self.run_all()
        self.assertEqual({v["result"] for v in report.values()}, {"passed"})
        self.assertNotIn("$groups", report)


if __name__ == "__main__":
    unittest.main()
