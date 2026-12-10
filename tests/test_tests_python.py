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
        groups = report.pop("_groups")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual({i: v["result"] for i, v in report.items()}, {
            "pkg.test_sample.Good.test_passes": "passed",
            "pkg.test_sample.Good.test_fails": "failed",
            "pkg.test_sample.Good.test_skipped": "skipped",
            "pkg.test_sample.Broken.test_never": "failed",
        })
        self.assertEqual(set(groups), {"pkg.test_sample.Good", "pkg.test_sample.Broken"})
        self.assertTrue(all(seconds > 0 for seconds in groups.values()))
        self.assertIn("setup", r.stdout)  # a failing group's output is shown
        if importlib.util.find_spec("psutil"):  # each test's load over its own span, for the runner's limit
            load = report["pkg.test_sample.Good.test_passes"]["load"]
            self.assertEqual(set(load), {"cpu", "own", "disk"})
            self.assertTrue(all(0 <= v <= 1 for v in load.values()), load)

    def test_the_ids_run_in_the_order_given(self):
        order = "import unittest\nfrom pathlib import Path\n\n\nclass Order(unittest.TestCase):\n" + "".join(
            f"    def test_{n}(self):\n        with open(Path(__file__).with_name('order.log'), 'a') as f:\n"
            f"            f.write('{n} ')\n\n" for n in "abc")
        (self.root / "pkg/test_order.py").write_text(order, encoding="utf-8")
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "ids.txt").write_text("".join(f"pkg.test_order.Order.test_{n}\n" for n in "cab"),
                                             encoding="utf-8")
            self.adapter("run", str(Path(d) / "ids.txt"), str(Path(d) / "report.json"))
        self.assertEqual((self.root / "pkg/order.log").read_text(encoding="utf-8"), "c a b ")

    def test_isolate_reports_no_group_wall(self):
        # one process per test: the key is the test's id, not its class, so the runner prints no group cost
        (self.root / "_echo/tests-python.json").write_text('{"dirs": ["pkg"], "isolate": "test"}',
                                                           encoding="utf-8")
        ids = [t["id"] for t in json.loads(self.adapter("list").stdout)]
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "ids.txt").write_text("\n".join(ids), encoding="utf-8")
            self.adapter("run", str(Path(d) / "ids.txt"), str(Path(d) / "report.json"))
            groups = json.loads((Path(d) / "report.json").read_text(encoding="utf-8"))["_groups"]
        self.assertEqual(set(groups), set(ids))  # test ids, never a class's separate processes folded together


if __name__ == "__main__":
    unittest.main()
