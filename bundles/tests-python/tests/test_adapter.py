"""tests-python: the adapter `python` of tests:adapters for unittest: tests found in the sources, a group per process."""
import importlib.util
import io
import json
import sys
import tempfile
import types
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

from echo.testkit import TestCase, environ, module

python = module("tests-python.adapter")
machine_load = module("tests.machine_load")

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


HUNG = '''import time
import unittest


class Hung(unittest.TestCase):
    def test_a(self): pass

    def test_b(self): time.sleep(60)

    def test_c(self): pass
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


WinCpu = namedtuple("scputimes", "user system idle interrupt dpc")
WinDisk = namedtuple("sdiskio", "read_count write_count read_bytes write_bytes read_time write_time")


class FakePsutil:
    """Counts the counter reads; anything else psutil offers (cpu_percent, a sampling thread) is not there."""

    def __init__(self):
        self.reads = 0

    def cpu_times(self):
        self.reads += 1
        return WinCpu(self.reads, 0, 100, 0, 0)

    def disk_io_counters(self):
        return WinDisk(0, 0, 0, 0, 0, 0)

    def Process(self):  # noqa: N802
        own = namedtuple("pcputimes", "user system children_user children_system")
        return types.SimpleNamespace(cpu_times=lambda: own(0.0, 0.0, 0.0, 0.0))


class JobsTests(unittest.TestCase):
    """The adapter's processes share the cores with the slots a split run borrowed; setting jobs overrides."""

    def jobs(self, cfg: dict | None = None, cores: int | None = 16, slots: int | str | None = None) -> int:
        env = {python.SLOTS_ENV: None if slots is None else str(slots)}
        with mock.patch.object(python.os, "cpu_count", return_value=cores), environ(env):
            return python.size_jobs(cfg or {"jobs": 0})

    def test_jobs_share_the_cores_over_the_slots_and_this_folder(self):
        for cores, slots, want in ((16, None, 16), (16, 0, 16), (16, 4, 3), (64, None, 16), (64, 4, 12),
                                   (2, 4, 1), (None, 1, 2), (16, "bad", 16)):
            with self.subTest(cores=cores, slots=slots):
                self.assertEqual(self.jobs(cores=cores, slots=slots), want)

    def test_an_explicit_jobs_setting_is_the_override(self):
        self.assertEqual(self.jobs({"jobs": 7}, cores=16, slots=4), 7)
        self.assertEqual(self.jobs({"jobs": 0}, cores=16, slots=4), 3)

    def test_the_run_uses_the_sized_jobs(self):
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

        with tempfile.TemporaryDirectory() as d:
            ids, report = Path(d) / "ids.txt", Path(d) / "report.json"
            ids.write_text("m.C.test_a\n", encoding="utf-8")
            for cfg, cores, slots, want in (({"jobs": 0, "isolate": "group"}, 16, None, 16),
                                            ({"jobs": 0, "isolate": "group"}, 16, 4, 3),
                                            ({"jobs": 7, "isolate": "group"}, 16, 4, 7),
                                            ({"jobs": 0, "isolate": "group"}, 2, 4, 1)):
                seen.clear()
                env = {python.SLOTS_ENV: None if slots is None else str(slots)}
                with mock.patch.object(python, "ThreadPoolExecutor", FakePool), \
                        mock.patch.object(python, "run_part", lambda *a, **k: ({}, "", {})), \
                        mock.patch.object(python.os, "cpu_count", return_value=cores), environ(env):
                    rc = python.cmd_run(cfg, str(ids), str(report), "")
                self.assertEqual((rc, seen), (0, [want]), (cores, slots))


class CounterReadsTests(unittest.TestCase):
    """Counters are read when a test starts and ends, nothing in between (no polling)."""

    def test_two_reads_per_test(self):
        class Case(unittest.TestCase):
            def test_a(self): pass

            def test_b(self): pass

            def test_c(self): self.fail("no")

        fake = FakePsutil()
        with mock.patch.object(machine_load, "psutil", fake), mock.patch.object(machine_load, "_process", None), \
                mock.patch.object(python, "machine_load", machine_load):
            suite = unittest.TestLoader().loadTestsFromTestCase(Case)
            result = unittest.TextTestRunner(stream=io.StringIO(), resultclass=python.Timed).run(suite)
        self.assertEqual(fake.reads, 6)
        self.assertEqual(len(result.report), 3)
        self.assertTrue(all(set(r["load"]) == {"cpu", "own", "disk"} for r in result.report.values()), result.report)

    def test_the_adapter_leaves_sys_path_alone(self):
        before = list(sys.path)
        spec = importlib.util.spec_from_file_location("python_adapter_path", python.__file__)
        spec.loader.exec_module(importlib.util.module_from_spec(spec))
        self.assertEqual(sys.path, before)  # its folder on it would shadow a project's own modules in its tests


class RunTests(TestCase):
    """The adapter on a project: list, then a run of every test, a group per process."""

    def setUp(self):
        self.p = self.project(units=["tests-python"], files={"pkg/__init__.py": "", "pkg/test_sample.py": SAMPLE})
        self.settings(dirs=["pkg"])

    def settings(self, **values):
        self.p.write("_echo/local/unit.json", json.dumps({
            "name": "local", "description": "the test project.", "api": 1, "requires": {"tests-python": ">=1"},
            "configure": {"tests-python": values}}))

    def adapter(self, *args):
        return self.p.run("tests-python", "adapter", *args)

    def listed(self) -> list[dict]:
        r = self.adapter("list", str(self.p.root))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def run_ids(self, ids: list[str], **env):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "ids.txt").write_text("\n".join(ids), encoding="utf-8")
            r = self.p.run("tests-python", "adapter", "run", str(self.p.root), str(Path(d) / "ids.txt"),
                           str(Path(d) / "report.json"), **({"env": env} if env else {}))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            return r, json.loads((Path(d) / "report.json").read_text(encoding="utf-8"))

    def test_list_and_run(self):
        listed = self.listed()
        ids = [t["id"] for t in listed]
        self.assertEqual(sorted(ids), ["pkg.test_sample.Broken.test_never", "pkg.test_sample.Good.test_fails",
                                       "pkg.test_sample.Good.test_passes", "pkg.test_sample.Good.test_skipped"])
        self.assertEqual({t["group"] for t in listed}, {"pkg.test_sample.Good", "pkg.test_sample.Broken"})
        self.assertEqual({t["file"] for t in listed}, {"pkg/test_sample.py"})
        r, report = self.run_ids(ids)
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

    def test_tests_answers_for_the_contract(self):
        r = self.p.run("tests", "adapter", "python")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("adapter python (tests-python:python): list 4 test(s)", r.stdout)

    def prepared(self, **settings):
        """A package of one class whose fixtures take a while (setUpClass 0.4s, tearDownClass 0.2s), as the only one."""
        self.p.write("pkg2/__init__.py", "")
        self.p.write("pkg2/test_prepared.py", PREPARED)
        self.settings(dirs=["pkg2"], **settings)

    def run_all(self) -> dict:
        _, report = self.run_ids([t["id"] for t in self.listed()])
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

    def test_a_test_over_the_hang_bound_is_stopped_as_timeout_and_its_group_goes_on(self):
        self.p.write("pkg/test_hung.py", HUNG)
        r, report = self.run_ids([f"pkg.test_hung.Hung.test_{x}" for x in "abc"], ECHO_TEST_TIMEOUT="1")
        self.assertEqual({i.rsplit("_", 1)[1]: v["result"] for i, v in report.items() if not i.startswith("$")},
                         {"a": "passed", "b": "timeout", "c": "passed"})
        self.assertGreaterEqual(report["pkg.test_hung.Hung.test_b"]["seconds"], 1)
        self.assertIn("timeout: pkg.test_hung.Hung.test_b ran over 1s", r.stdout)

    def test_a_group_runs_its_tests_in_the_order_given(self):
        self.p.write("pkg/test_order.py", ORDERED)
        _, report = self.run_ids([f"pkg.test_order.Ordered.test_{x}" for x in "cab"])
        self.assertEqual((self.p.root / "order.txt").read_text(encoding="utf-8"), "cab")
        self.assertIs(report["$ordered"], True)  # and the report says so: the filler may call a failure order-dependent

    def test_with_a_process_per_test_no_test_has_a_group(self):
        self.prepared(isolate="test")
        listed = self.listed()
        self.assertEqual(len(listed), 2)
        self.assertTrue(all("group" not in t for t in listed), listed)
        report = self.run_all()
        self.assertEqual({v["result"] for v in report.values()}, {"passed"})
        self.assertNotIn("$groups", report)

    def test_a_bad_setting_is_refused(self):
        self.settings(isolate="class")
        r = self.adapter("list", str(self.p.root))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("isolate", r.stdout + r.stderr)

    def test_list_fails_when_git_ls_files_fails(self):
        r = self.p.run("tests-python", "adapter", "list", str(self.p.root),
                       env={"GIT_DIR": str(self.p.tmp / "no-such-git-dir")})
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("[]", r.stdout.strip())


if __name__ == "__main__":
    unittest.main()
