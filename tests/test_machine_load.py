import importlib.util
import subprocess
import sys
import types
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

from tests.helpers import tags

SCRIPTS = Path(__file__).resolve().parent.parent / "bundles/tests/files/scripts"


def load_module(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


machine_load = load_module("machine_load_under_test", "machine_load.py")
tests_script = load_module("tests_script_under_test", "tests.py")

WinCpu = namedtuple("scputimes", "user system idle interrupt dpc")
LinuxCpu = namedtuple("scputimes", "user nice system idle iowait irq softirq steal guest guest_nice")
WinDisk = namedtuple("sdiskio", "read_count write_count read_bytes write_bytes read_time write_time")
LinuxDisk = namedtuple("sdiskio", "read_count write_count read_bytes write_bytes read_time write_time "
                                  "read_merged_count write_merged_count busy_time")


@tags("fast")
class LoadTests(unittest.TestCase):
    def test_cpu_is_the_busy_share_of_all_cores(self):
        a = (0.0, WinCpu(10, 5, 85, 0, 0), None)
        b = (1.0, WinCpu(22, 8, 90, 0, 0), None)  # busy +15 of +20
        self.assertEqual(machine_load.between(a, b), {"cpu": 0.75, "disk": 0.0})

    def test_linux_iowait_is_idle_and_guest_is_not_counted_twice(self):
        a = (0.0, LinuxCpu(10, 0, 0, 80, 10, 0, 0, 0, 5, 0), None)
        b = (1.0, LinuxCpu(20, 0, 0, 100, 20, 0, 0, 0, 10, 0), None)  # busy +10 of +40 (guest is in user)
        self.assertEqual(machine_load.between(a, b)["cpu"], 0.25)

    def test_disk_is_the_busy_share_of_the_wall_time(self):
        cpu = WinCpu(0, 0, 100, 0, 0)
        linux = machine_load.between((0.0, cpu, LinuxDisk(0, 0, 0, 0, 9000, 9000, 0, 0, 1000)),
                                     (2.0, cpu, LinuxDisk(0, 0, 0, 0, 9000, 9000, 0, 0, 1500)))
        self.assertEqual(linux["disk"], 0.25)  # busy_time, not the overlapping read + write times
        win = machine_load.between((0.0, cpu, WinDisk(0, 0, 0, 0, 100, 100)), (2.0, cpu, WinDisk(0, 0, 0, 0, 300, 600)))
        self.assertEqual(win["disk"], 0.35)
        several = machine_load.between((0.0, cpu, WinDisk(0, 0, 0, 0, 0, 0)), (1.0, cpu, WinDisk(0, 0, 0, 0, 3000, 0)))
        self.assertEqual(several["disk"], 1.0)

    def test_no_psutil_no_load(self):
        with mock.patch.object(machine_load, "psutil", None):
            self.assertIsNone(machine_load.snapshot())
        self.assertIsNone(machine_load.between(None, None))
        self.assertEqual(machine_load.multiplier(None), 1.0)

    def test_a_real_interval(self):
        if machine_load.psutil is None:
            self.skipTest("no psutil")
        load = machine_load.between(machine_load.snapshot(), machine_load.snapshot())
        self.assertTrue(all(0 <= load[k] <= 1 for k in ("cpu", "disk")), load)

    def test_multiplier_is_one_over_the_free_share_up_to_the_cap(self):
        m = machine_load.multiplier
        self.assertEqual(m({"cpu": 0.0, "disk": 0.0}), 1.0)
        self.assertEqual(m({"cpu": 0.5, "disk": 0.1}), 2.0)
        self.assertEqual(m({"cpu": 0.1, "disk": 0.75}), 4.0)  # the busier resource
        self.assertEqual(m({"cpu": 0.8, "disk": 0.0}), 5.0)
        self.assertEqual(m({"cpu": 1.0, "disk": 1.0}), 5.0)
        self.assertEqual(m({"cpu": 0.95, "disk": 0.0}, cap=10), 10.0)
        self.assertEqual(m({"cpu": 0.5, "disk": 0.0}, cap=1), 1.0)  # off


@tags("fast")
class DepsTests(unittest.TestCase):
    """`tests.py deps` on echo:bundles-changed: psutil by pip, else one open record in problems."""

    def setUp(self):
        self.records = []
        self.problems = types.SimpleNamespace(items=lambda: list(self.records),
                                              add=lambda text, source: self.records.append(
                                                  {"text": text, "source": source}))

    def deps(self, found: bool, pip_code: int):
        pip = subprocess.CompletedProcess([], pip_code, "", "ERROR: no network\n")
        with mock.patch.object(tests_script.importlib.util, "find_spec", return_value=object() if found else None), \
                mock.patch.object(tests_script.subprocess, "run", return_value=pip) as run, \
                mock.patch.dict(sys.modules, {"problems": self.problems}):
            return tests_script.cmd_deps(), run

    def test_present_nothing_to_do(self):
        code, run = self.deps(True, 1)
        self.assertEqual(code, 0)
        run.assert_not_called()
        self.assertEqual(self.records, [])

    def test_installed_by_pip(self):
        code, run = self.deps(False, 0)
        self.assertEqual(code, 0)
        cmd = run.call_args[0][0]
        self.assertEqual(cmd[:4], [sys.executable, "-m", "pip", "install"])
        self.assertEqual(cmd[-1], "psutil")
        self.assertEqual("--user" in cmd, sys.prefix == sys.base_prefix)
        self.assertEqual(self.records, [])

    def test_pip_fails_one_problem_and_the_install_goes_on(self):
        self.assertEqual(self.deps(False, 1)[0], 0)
        self.assertEqual(self.deps(False, 1)[0], 0)
        self.assertEqual(len(self.records), 1)
        self.assertEqual(self.records[0]["source"], "tests")
        self.assertIn("could not install psutil (ERROR: no network)", self.records[0]["text"])
        self.assertIn("not scaled by the machine's load", self.records[0]["text"])

    def test_pip_fails_without_problems_bundle_the_trigger_fails(self):
        with mock.patch.dict(sys.modules, {"problems": None}):
            pip = subprocess.CompletedProcess([], 1, "", "ERROR: no network\n")
            with mock.patch.object(tests_script.importlib.util, "find_spec", return_value=None), \
                    mock.patch.object(tests_script.subprocess, "run", return_value=pip), \
                    mock.patch("sys.stderr"):
                self.assertEqual(tests_script.cmd_deps(), 1)


if __name__ == "__main__":
    unittest.main()
