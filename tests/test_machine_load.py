import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock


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


class LoadTests(unittest.TestCase):
    def test_cpu_is_the_busy_share_of_all_cores(self):
        a = (0.0, WinCpu(10, 5, 85, 0, 0), None, None)
        b = (1.0, WinCpu(22, 8, 90, 0, 0), None, None)  # busy +15 of +20
        self.assertEqual(machine_load.between(a, b), {"cpu": 0.75, "own": 0.0, "disk": 0.0})

    def test_the_test_own_cpu_is_not_load(self):
        a = (0.0, WinCpu(0, 0, 0, 0, 0), None, 3.0)
        b = (1.0, WinCpu(1, 0, 1, 0, 0), None, 4.0)  # 2 cores, 1 busy all along: the test itself
        self.assertEqual(machine_load.between(a, b), {"cpu": 0.0, "own": 0.5, "disk": 0.0})
        self.assertEqual(machine_load.multiplier(machine_load.between(a, b)), 1.0)
        b = (1.0, WinCpu(1.5, 0, 0.5, 0, 0), None, 4.0)  # another process takes half of the other core
        self.assertEqual(machine_load.between(a, b), {"cpu": 0.25, "own": 0.5, "disk": 0.0})

    def test_linux_iowait_is_idle_and_guest_is_not_counted_twice(self):
        a = (0.0, LinuxCpu(10, 0, 0, 80, 10, 0, 0, 0, 5, 0), None, None)
        b = (1.0, LinuxCpu(20, 0, 0, 100, 20, 0, 0, 0, 10, 0), None, None)  # busy +10 of +40 (guest is in user)
        self.assertEqual(machine_load.between(a, b)["cpu"], 0.25)

    def test_disk_is_the_busy_share_of_the_wall_time(self):
        cpu = WinCpu(0, 0, 100, 0, 0)
        linux = machine_load.between((0.0, cpu, LinuxDisk(0, 0, 0, 0, 9000, 9000, 0, 0, 1000), None),
                                     (2.0, cpu, LinuxDisk(0, 0, 0, 0, 9000, 9000, 0, 0, 1500), None))
        self.assertEqual(linux["disk"], 0.25)  # busy_time, not the overlapping read + write times
        win = machine_load.between((0.0, cpu, WinDisk(0, 0, 0, 0, 100, 100), None),
                                   (2.0, cpu, WinDisk(0, 0, 0, 0, 300, 600), None))
        self.assertEqual(win["disk"], 0.35)
        several = machine_load.between((0.0, cpu, WinDisk(0, 0, 0, 0, 0, 0), None),
                                       (1.0, cpu, WinDisk(0, 0, 0, 0, 3000, 0), None))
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
        self.assertEqual(m({"cpu": 0.0, "own": 0.0, "disk": 0.0}), 1.0)
        self.assertEqual(m({"cpu": 0.0, "own": 1.0, "disk": 0.0}), 1.0)  # the test's own work is no excuse
        self.assertEqual(m({"cpu": 0.5, "own": 0.1, "disk": 0.1}), 2.0)
        self.assertEqual(m({"cpu": 0.1, "own": 0.1, "disk": 0.75}), 4.0)  # the busier resource
        self.assertEqual(m({"cpu": 0.8, "own": 0.2, "disk": 0.0}), 5.0)
        self.assertEqual(m({"cpu": 1.0, "own": 0.0, "disk": 1.0}), 5.0)
        self.assertEqual(m({"cpu": 0.95, "own": 0.05, "disk": 0.0}, cap=10), 10.0)
        self.assertEqual(m({"cpu": 0.5, "own": 0.5, "disk": 0.0}, cap=1), 1.0)  # off

    def test_parallel_run(self):
        m = machine_load.multiplier
        # 8 jobs on 16 cores: 7 others -> x1.78; such runs here slowed up to 2-3x well before the cores ran short
        self.assertEqual(m({"cpu": 7 / 16, "own": 1 / 16, "disk": 0.0}), 1.78)
        # 8 jobs on 8 cores (jobs = cores): every core busy, the excess is invisible -> the cap, by design
        self.assertEqual(m({"cpu": 7 / 8, "own": 1 / 8, "disk": 0.0}), 5.0)

    def test_a_measured_slowdown_below_saturation_is_excused(self):
        # test_team_hooks_path_gets_no_stubs: 0.8s alone, 2.0s beside 57% of the cores busy (fast: 1.5s)
        self.assertGreater(1.5 * machine_load.multiplier({"cpu": 0.568, "own": 0.008, "disk": 0.002}), 2.0)


FAST = tests_script.Speed("fast", 0.5, 5)  # measured: the median of its runs


class JudgeTests(unittest.TestCase):
    """The runner's verdict on one passed test of speed fast under a load: too-slow over medium's 5s."""

    def judge(self, seconds: float, *load: dict | None, result: str = "passed") -> dict:
        """load: the adapter's "load" for the test; none given: the adapter reports none."""
        run = tests_script.Run(None, dict(tests_script.LIMITS))
        test = tests_script.Test("fake:t1", "fake", "a.fake", frozenset(), FAST)
        return run.judge(test, {"result": result, "seconds": seconds, **({"load": load[0]} if load else {})})

    def test_idle_machine_limits_as_before(self):
        r = self.judge(6.0, {"cpu": 0.0, "own": 0.1, "disk": 0.0})
        self.assertEqual((r["result"], r["multiplier"], r["limit"]), ("too-slow", 1.0, 5.0))
        self.assertEqual(tests_script.why_slow(r), " (6.0s > 5s)")
        self.assertEqual(self.judge(4.9, {"cpu": 0.0, "own": 0.1, "disk": 0.0})["result"], "passed")

    def test_one_speed_of_headroom(self):
        r = self.judge(2.0, {"cpu": 0.0, "own": 0.1, "disk": 0.0})  # over fast's 1.5s, within medium's 5s
        self.assertEqual(r["result"], "passed")
        self.assertNotIn("under_load", r)
        test = tests_script.Test("fake:t1", "fake", "a.fake", frozenset(), tests_script.Speed("very-slow", 90, 3))
        self.assertEqual(test.allowed(tests_script.LIMITS), 150.0)  # no speed after very-slow
        self.assertEqual(tests_script.Test("fake:t2", "fake", "a.fake", frozenset()).allowed(tests_script.LIMITS),
                         150.0)  # new
        allowed = {name: tests_script.Test("fake:t3", "fake", "a.fake", frozenset(),
                                           tests_script.Speed(name, 1, 1)).allowed(tests_script.LIMITS)
                   for name in ("fast", "medium", "slow")}
        self.assertEqual(allowed, {"fast": 5.0, "medium": 15.0, "slow": 60.0})  # slow: 4 x 15s, not very-slow's 150s

    def test_no_psutil_limits_as_before(self):
        r = self.judge(6.0, None)
        self.assertEqual((r["result"], r["load"], r["multiplier"], r["bare"]), ("too-slow", None, 1.0, "no-psutil"))
        self.assertEqual(self.judge(6.0)["bare"], "no-load")

    def test_cpu_load_passes_under_the_grown_limit_and_is_noted(self):
        r = self.judge(9.5, {"cpu": 0.5, "own": 0.5, "disk": 0.0})
        self.assertEqual((r["result"], r["multiplier"], r.get("under_load")), ("passed", 2.0, True))
        self.assertEqual(tests_script.why_slow(r), " (9.5s <= 5s x2 = 10.0s; load cpu 50%, disk 0%)")
        r = self.judge(10.5, {"cpu": 0.5, "own": 0.5, "disk": 0.0})
        self.assertEqual(r["result"], "too-slow")
        self.assertNotIn("under_load", r)

    def test_busy_disk_is_load_too(self):
        r = self.judge(9.5, {"cpu": 0.0, "own": 0.1, "disk": 0.5})
        self.assertEqual((r["result"], r["multiplier"], r.get("under_load")), ("passed", 2.0, True))
        self.assertEqual(self.judge(10.5, {"cpu": 0.0, "own": 0.1, "disk": 0.5})["result"], "too-slow")

    def test_a_test_within_the_bare_limit_is_not_noted(self):
        r = self.judge(4.0, {"cpu": 0.9, "own": 0.1, "disk": 0.0})
        self.assertEqual(r["result"], "passed")
        self.assertNotIn("under_load", r)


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


class CounterReadsTests(unittest.TestCase):
    """Counters are read when a test starts and ends, nothing in between (no polling)."""

    def test_two_reads_per_test_in_the_python_adapter(self):
        adapter = importlib.util.spec_from_file_location(
            "python_adapter_reads", SCRIPTS.parents[2] / "tests-python/files/scripts/test-adapters/python.py")
        python = importlib.util.module_from_spec(adapter)
        adapter.loader.exec_module(python)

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
        spec = importlib.util.spec_from_file_location(
            "python_adapter_path", SCRIPTS.parents[2] / "tests-python/files/scripts/test-adapters/python.py")
        spec.loader.exec_module(importlib.util.module_from_spec(spec))
        self.assertEqual(sys.path, before)  # scripts/ on it would shadow a project's own modules in its tests


class UnscaledTests(unittest.TestCase):
    """`run` says which passed tests kept their bare limits, and why."""

    def setUp(self):
        self.records = []
        self.problems = types.SimpleNamespace(items=lambda: list(self.records),
                                              add=lambda text, source, echo=False, kind=None: self.records.append(
                                                  {"text": text, "source": source, "echo": echo, "kind": kind}))
        self.run_ = tests_script.Run(None, dict(tests_script.LIMITS))
        self.tests = {"python": tests_script.Test("python:t1", "python", "a.py", frozenset(), FAST),
                      "dotnet": tests_script.Test("dotnet:t2", "dotnet", "B.cs", frozenset(), FAST)}

    def unscaled(self, reports: dict[str, dict]) -> list[str]:
        """reports: adapter -> the adapter's report of its test; judged by the runner, then told."""
        results = {self.tests[a].id: self.run_.judge(self.tests[a], r) for a, r in reports.items()}
        with mock.patch.dict(sys.modules, {"problems": self.problems}):
            return tests_script.unscaled(list(self.tests.values()), results)

    def test_every_test_scaled_nothing_to_say(self):
        load = {"cpu": 0, "own": 0, "disk": 0}
        self.assertEqual(self.unscaled({a: {"result": "passed", "seconds": 1, "load": load} for a in self.tests}), [])

    def test_an_adapter_without_load_is_named_and_psutil_is_not_blamed(self):
        lines = self.unscaled({"python": {"result": "passed", "seconds": 1, "load": {"cpu": 0, "own": 0, "disk": 0}},
                               "dotnet": {"result": "passed", "seconds": 1}})
        self.assertEqual(lines, ["limits unscaled for 1 test(s): adapter dotnet reports no load per test"])
        self.assertEqual(self.records, [])

    def test_psutil_missing_in_an_adapter_is_said_and_recorded_once(self):
        reports = {"python": {"result": "passed", "seconds": 1, "load": None},
                   "dotnet": {"result": "passed", "seconds": 1}}
        lines = self.unscaled(reports)
        self.unscaled(reports)
        self.assertEqual(len(lines), 2)
        self.assertIn("limits unscaled for 1 test(s): psutil is missing for", lines[0])
        self.assertIn("(adapter python)", lines[0])
        self.assertIn("run tests deps", lines[0])
        self.assertEqual(lines[1], "limits unscaled for 1 test(s): adapter dotnet reports no load per test")
        self.assertEqual(len(self.records), 1)
        self.assertTrue(self.records[0]["text"].startswith("tests: psutil is missing"))
        self.assertTrue(self.records[0]["echo"])  # echo's own failure
        self.assertEqual(self.records[0]["kind"], tests_script.NO_PSUTIL)  # one report title for every consumer

    def test_without_the_problems_bundle_the_warning_still_prints(self):
        # no problems bundle: the record is skipped, the warning line still comes out and nothing crashes
        results = {self.tests["python"].id: self.run_.judge(self.tests["python"],
                                                            {"result": "passed", "seconds": 1, "load": None})}
        with mock.patch.dict(sys.modules, {"problems": None}):
            lines = tests_script.unscaled([self.tests["python"]], results)
        self.assertEqual(len(lines), 1)
        self.assertIn("psutil is missing for", lines[0])
        self.assertIn("run tests deps", lines[0])

    def test_only_passed_tests_count(self):
        # a group that died in setUpClass: failed, seconds 0, no load; a limit does not apply to it
        lines = self.unscaled({"python": {"result": "failed", "seconds": 0},
                               "dotnet": {"result": "skipped", "seconds": 0, "load": None}})
        self.assertEqual(lines, [])
        self.assertEqual(self.records, [])

    def test_a_bad_load_cap_falls_back_to_the_default(self):
        with mock.patch("sys.stdout"):
            self.assertEqual(tests_script.load_cap({"load_cap": "x"}), machine_load.CAP)
            self.assertEqual(tests_script.load_cap({"load_cap": 0.5}), machine_load.CAP)
        self.assertEqual(tests_script.load_cap({"load_cap": 1}), 1.0)
        self.assertEqual(tests_script.load_cap({}), machine_load.CAP)


class CloseTests(unittest.TestCase):
    """An open 'psutil is missing' problem closes once psutil is importable again."""

    def setUp(self):
        self.closed = []
        self.open = [{"id": 7, "text": f"{tests_script.NO_PSUTIL} for python (adapter python); ..."},
                     {"id": 8, "text": "another open problem"}]
        self.problems = types.SimpleNamespace(
            items=lambda: [dict(p) for p in self.open],
            close=lambda ids, root=None: self.closed.extend(ids))

    def test_closes_the_open_psutil_problem_only(self):
        with mock.patch.dict(sys.modules, {"problems": self.problems}):
            self.assertTrue(tests_script.close(tests_script.NO_PSUTIL))
        self.assertEqual(self.closed, [7])

    def test_without_a_matching_problem_nothing_closes(self):
        self.open = [self.open[1]]
        with mock.patch.dict(sys.modules, {"problems": self.problems}):
            tests_script.close(tests_script.NO_PSUTIL)
        self.assertEqual(self.closed, [])

    def test_without_the_problems_bundle_it_is_a_noop(self):
        with mock.patch.dict(sys.modules, {"problems": None}):
            self.assertFalse(tests_script.close(tests_script.NO_PSUTIL))

    def test_a_run_closes_it_when_psutil_is_importable(self):
        with mock.patch.object(tests_script.importlib.util, "find_spec", return_value=object()), \
                mock.patch.object(tests_script, "close") as closed:
            self.assertEqual(tests_script.cmd_run([], None, False), 0)
        closed.assert_called_once_with(tests_script.NO_PSUTIL)

    def test_a_run_without_psutil_keeps_the_problem_open(self):
        with mock.patch.object(tests_script.importlib.util, "find_spec", return_value=None), \
                mock.patch.object(tests_script, "close") as closed:
            self.assertEqual(tests_script.cmd_run([], None, False), 0)
        closed.assert_not_called()


class DepsTests(unittest.TestCase):
    """`tests.py deps` on echo:bundles-changed: psutil by pip, else one open record in problems."""

    def setUp(self):
        self.records = []
        self.problems = types.SimpleNamespace(items=lambda: list(self.records),
                                              add=lambda text, source, echo=False, kind=None: self.records.append(
                                                  {"text": text, "source": source, "echo": echo, "kind": kind}))

    def deps(self, found: bool, pip_code: int):
        pip = subprocess.CompletedProcess([], pip_code, "", "ERROR: no network\n")
        with mock.patch.object(tests_script.importlib.util, "find_spec", return_value=object() if found else None), \
                mock.patch.object(tests_script.subprocess, "run", return_value=pip) as run, \
                mock.patch.dict(sys.modules, {"problems": self.problems}), mock.patch("sys.stdout"):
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
        self.assertTrue(self.records[0]["echo"])
        self.assertIn("could not install psutil (ERROR: no network)", self.records[0]["text"])
        self.assertIn("not scaled by the machine's load", self.records[0]["text"])

    def test_pip_fails_without_problems_bundle_the_trigger_fails(self):
        with mock.patch.dict(sys.modules, {"problems": None}):
            pip = subprocess.CompletedProcess([], 1, "", "ERROR: no network\n")
            with mock.patch.object(tests_script.importlib.util, "find_spec", return_value=None), \
                    mock.patch.object(tests_script.subprocess, "run", return_value=pip), \
                    mock.patch("sys.stderr"):
                self.assertEqual(tests_script.cmd_deps(), 1)


class Clock:
    """A fake monotonic clock: now() reads it, the test moves it."""

    def __init__(self):
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


class BudgetTests(unittest.TestCase):
    """A budget of clean seconds: each wall second spends 1 / multiplier(the load by others over it)."""

    def budget(self, seconds: float, *loads: dict | None,
               cap: float = machine_load.CAP) -> tuple["machine_load.Budget", Clock]:
        """loads: what the meter sees on each tick, in turn."""
        clock, seen = Clock(), list(loads)
        return machine_load.Budget(seconds, cap, meter=lambda: seen.pop(0), now=clock), clock

    def test_an_idle_machine_spends_it_at_wall_speed(self):
        b, clock = self.budget(10, {"cpu": 0.0, "own": 0.5, "disk": 0.0})
        clock.t += 4
        self.assertEqual(b.tick(), 6.0)
        self.assertEqual((b.spent, b.wall()), (4.0, 4.0))

    def test_a_loaded_second_spends_less_and_the_load_changes_as_it_goes(self):
        b, clock = self.budget(10, {"cpu": 0.8, "own": 0.1, "disk": 0.0}, {"cpu": 0.5, "own": 0.1, "disk": 0.0},
                               {"cpu": 0.75, "own": 0.1, "disk": 0.0}, {"cpu": 0.0, "own": 0.1, "disk": 0.0})
        for wall in (5, 4, 8):  # x5, x2, x4
            clock.t += wall
            b.tick()
        self.assertAlmostEqual(b.spent, 1 + 2 + 2)
        self.assertEqual(b.left(), 5.0)
        clock.t += 5  # idle again
        self.assertEqual(b.tick(), 0.0)  # spent only now, after 22s wall
        line = b.verdict()
        self.assertTrue(line.startswith("budget: 10.0s clean of 10s spent in 22.0s wall; load by others: "), line)
        self.assertTrue(line.endswith("cpu 55% (peak 80%), x3.18 (peak x5, cap 5)"), line)

    def test_the_run_s_own_work_is_no_load(self):
        b, clock = self.budget(10, {"cpu": 0.0, "own": 1.0, "disk": 0.0})
        clock.t += 3
        self.assertEqual(b.tick(), 7.0)

    def test_load_rising_mid_run_moves_the_end_out(self):
        idle, busy = {"cpu": 0.0, "own": 0.1, "disk": 0.0}, {"cpu": 0.8, "own": 0.1, "disk": 0.0}
        b, clock = self.budget(10, idle, busy, busy)
        clock.t += 6
        self.assertEqual(b.tick(), 4.0)  # idle: wall speed
        clock.t += 10  # past the 10s a wall clock would have ended at
        self.assertEqual(b.tick(), 2.0)  # x5: 10 wall seconds spent 2
        clock.t += 10
        self.assertEqual(b.tick(), 0.0)  # spent at 26s wall, not 10

    def test_load_dropping_spends_at_full_rate_again(self):
        idle, busy = {"cpu": 0.0, "own": 0.1, "disk": 0.0}, {"cpu": 0.8, "own": 0.1, "disk": 0.0}
        b, clock = self.budget(10, busy, idle, idle)
        clock.t += 10
        self.assertEqual(b.tick(), 8.0)  # x5
        clock.t += 3
        self.assertEqual(b.tick(), 5.0)  # idle again: a wall second is a clean second
        clock.t += 5
        self.assertEqual(b.tick(), 0.0)

    def test_the_cap_bounds_how_slow_it_spends(self):
        b, clock = self.budget(10, {"cpu": 0.99, "own": 0.0, "disk": 0.0})  # 1 / (1 - u) would be 100
        clock.t += 10
        self.assertEqual(b.tick(), 8.0)  # x5, the cap
        self.assertIn("(peak x5, cap 5)", b.verdict())
        capped, clock = self.budget(10, {"cpu": 0.99, "own": 0.0, "disk": 0.0}, cap=2.0)  # "load_cap": 2
        clock.t += 10
        self.assertEqual(capped.tick(), 5.0)

    def test_disk_is_no_load_of_the_budget(self):
        """Disk busy time has no per-process split: the run's own copies and git would stretch its own budget."""
        b, clock = self.budget(10, {"cpu": 0.0, "own": 0.3, "disk": 0.9})
        clock.t += 4
        self.assertEqual(b.tick(), 6.0)  # wall speed, as idle
        self.assertTrue(b.verdict().endswith("load by others: cpu 0% (peak 0%), x1.00 (peak x1, cap 5)"), b.verdict())
        self.assertEqual(machine_load.multiplier({"cpu": 0.0, "disk": 0.9}), 5.0)  # a test's limit still counts it

    def test_the_filler_s_window_adds_to_the_run_s_verdict(self):
        run, clock = self.budget(10, {"cpu": 0.8, "own": 0.0, "disk": 0.0})
        clock.t += 10
        run.tick()  # x5: 2s clean in 10s wall
        window, wclock = self.budget(9, {"cpu": 0.0, "own": 0.0, "disk": 0.0})
        wclock.t += 6
        window.tick()
        run.absorb(window)
        self.assertEqual((run.spent, run.wall()), (8.0, 16.0))
        self.assertTrue(run.verdict().startswith("budget: 8.0s clean of 10s spent in 16.0s wall; load by others: "
                                                 "cpu 50% (peak 80%), x3.50 (peak x5, cap 5)"), run.verdict())

    def test_a_window_grown_for_the_filler_is_in_the_verdict(self):
        idle = {"cpu": 0.0, "own": 0.0, "disk": 0.0}
        b, clock = self.budget(10, idle, idle)
        clock.t += 10
        self.assertEqual(b.tick(), 0.0)
        b.grow(2.0)  # the filler's minimum needs 2s more than was left
        clock.t += 2
        self.assertEqual(b.tick(), 0.0)
        self.assertTrue(b.verdict().startswith("budget: 12.0s clean of 10s + 2.0s for the filler spent in 12.0s "
                                               "wall; "), b.verdict())

    def test_without_the_job_the_verdict_says_own_cpu_is_live_processes_only(self):
        class Fake(machine_load.Meter):
            def __init__(self):  # no snapshot: the note is all this test reads
                pass

            def __call__(self):
                return {"cpu": 0.0, "own": 0.0, "disk": 0.0}
        clock = Clock()
        b = machine_load.Budget(10, meter=Fake(), now=clock)
        clock.t += 1
        b.tick()
        self.assertNotIn("own CPU", b.verdict())
        with mock.patch.object(machine_load, "_job_error", "OSError: [WinError 5] Access is denied"):
            self.assertTrue(b.verdict().endswith("; own CPU: live processes only (no job: OSError: [WinError 5] "
                                                 "Access is denied)"), b.verdict())

    def test_a_job_that_cannot_be_made_keeps_its_first_error(self):
        if os.name != "nt":
            self.skipTest("the Job object is Windows'")
        with mock.patch.object(machine_load, "_job", None), mock.patch.object(machine_load, "_job_error", None), \
                mock.patch.object(machine_load, "_make_job", side_effect=OSError(5, "Access is denied")):
            self.assertIsNone(machine_load._job_seconds())
            self.assertIs(machine_load._job, False)
            self.assertEqual(machine_load._job_error, "OSError: [Errno 5] Access is denied")
            self.assertIsNone(machine_load._job_seconds())  # not tried again

    def test_without_psutil_clean_seconds_are_wall_seconds(self):
        b, clock = self.budget(10, None)
        clock.t += 3
        self.assertEqual(b.tick(), 7.0)
        self.assertEqual(b.verdict(), "budget: 3.0s clean of 10s spent in 3.0s wall; no load read (psutil missing): "
                                      "clean seconds are wall seconds")

    def test_the_run_s_process_tree_is_its_own_cpu(self):
        cpu = WinCpu(0, 0, 0, 0, 0)
        a = (0.0, cpu, None, {(1, 1.0): 5.0, (2, 2.0): 1.0, (3, 3.0): 2.0})
        b = (1.0, WinCpu(3, 0, 1, 0, 0), None, {(1, 1.0): 5.5, (3, 3.0): 2.5, (4, 9.0): 1.0})  # 2 ended, 4 is new
        self.assertEqual(machine_load.between(a, b), {"cpu": 0.25, "own": 0.5, "disk": 0.0})

    def test_a_failed_sample_is_no_load_and_the_clock_goes_on(self):
        """The verdict counts the failed samples and names the first error: a bug is not hidden as no load."""
        def broken():
            raise AttributeError("'NoneType' object has no attribute 'cpu_times'")  # a bug, not a load
        clock = Clock()
        b = machine_load.Budget(10, meter=broken, now=clock)
        clock.t += 3
        self.assertEqual(b.tick(), 7.0)
        clock.t += 1
        b.tick()
        self.assertEqual(b.verdict(), "budget: 4.0s clean of 10s spent in 4.0s wall; no load read (its samples "
                                      "failed): clean seconds are wall seconds; 2 load samples failed, read as no "
                                      "load (first: AttributeError: 'NoneType' object has no attribute 'cpu_times')")

    def test_a_counter_read_raises_only_os_and_psutil_errors_as_unreadable(self):
        self.assertNotIn(AttributeError, machine_load.ERRORS)
        self.assertNotIn(RuntimeError, machine_load.ERRORS)

    def test_posix_a_reaped_child_s_time_moves_into_its_parent_s_and_the_sum_keeps_it(self):
        a = (0.0, WinCpu(0, 0, 0, 0, 0), None, 8.0)  # parent 6 (its children 0), child 2
        b = (1.0, WinCpu(3, 0, 1, 0, 0), None, 8.5)  # the child ended after 0.5 more: reaped, the parent's 8.5
        self.assertEqual(machine_load.between(a, b), {"cpu": 0.625, "own": 0.125, "disk": 0.0})
        c = (2.0, WinCpu(4, 0, 4, 0, 0), None, 7.0)  # one reaped by init: its time left the tree, no negative work
        self.assertEqual(machine_load.between(b, c)["own"], 0.0)

    def test_a_process_of_the_tree_that_ends_while_read_is_left_out(self):
        if machine_load.psutil is None:
            self.skipTest("no psutil")
        times = namedtuple("pcputimes", "user system")

        def gone():
            raise machine_load.psutil.NoSuchProcess(7)  # not an OSError
        live = types.SimpleNamespace(pid=1, create_time=lambda: 1.0, cpu_times=lambda: times(2.0, 1.0))
        dead = types.SimpleNamespace(pid=7, create_time=lambda: 7.0, cpu_times=gone)
        live.children = lambda recursive: [dead]
        with mock.patch.object(machine_load, "_process", live), \
                mock.patch.object(machine_load, "_job_seconds", return_value=None):
            with mock.patch.object(machine_load, "_CHILDREN", False):  # Windows without the job: per process
                self.assertEqual(machine_load._tree_seconds(), {(1, 1.0): 3.0})
            reaped = namedtuple("pcputimes", "user system children_user children_system")
            live.cpu_times = lambda: reaped(2.0, 1.0, 4.0, 0.5)
            with mock.patch.object(machine_load, "_CHILDREN", True):  # POSIX: with its reaped children, summed
                self.assertEqual(machine_load._tree_seconds(), 7.5)

    def test_a_real_tree_sample(self):
        if machine_load.psutil is None:
            self.skipTest("no psutil")
        meter = machine_load.Meter()
        load = meter()
        self.assertTrue(all(0 <= load[k] <= 1 for k in ("cpu", "own", "disk")), load)


SLEEPER = """import json, sys, time
from pathlib import Path
ids = Path(sys.argv[2]).read_text().split()
time.sleep(sum(20.0 if i == "long" else 0.8 for i in ids))
Path(sys.argv[3]).write_text(json.dumps({i: {"result": "passed", "seconds": 0.8} for i in ids}))
"""
IDLE, BUSY = {"cpu": 0.0, "own": 0.1, "disk": 0.0}, {"cpu": 0.8, "own": 0.1, "disk": 0.0}  # x1, x5
# a copy- and git-heavy adapter: 200 short processes one after another, each burning 20ms of CPU (it writes what it
# burned to cpu.txt), and 2 MB written after each (up to 400 MB); far longer than the budget
SPAWNER = """import subprocess, sys
from pathlib import Path
here = Path(__file__).parent
with open(here / "blob.bin", "wb") as blob:
    for _ in range(200):
        subprocess.run([sys.executable, str(here / "burn.py"), str(here / "cpu.txt")])
        blob.write(bytes(2 << 20))
        blob.flush()
"""
BURN = """import sys, time
t = time.process_time()
while time.process_time() - t < 0.02:
    pass
with open(sys.argv[1], "a") as f:
    f.write(f"{time.process_time() - t} ")
"""


class BudgetRunTests(unittest.TestCase):
    """A run with a budget on a fixture adapter: `short` takes 0.8s, `long` 20s (a kill never races its end).
    Killed only when the clean seconds are spent."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name)
        adapters = cls.folder / tests_script.ADAPTERS.relative_to(tests_script.ROOT)
        adapters.mkdir(parents=True)
        (adapters / "sleeper.py").write_text(SLEEPER, encoding="utf-8")
        (adapters / "spawner.py").write_text(SPAWNER, encoding="utf-8")
        (adapters / "burn.py").write_text(BURN, encoding="utf-8")
        cls.adapters = adapters
        cls.tests = {n: tests_script.Test(f"sleeper:{n}", "sleeper", "a.sleep", frozenset(), FAST)
                     for n in ("short", "long")}
        cls.tests["spawn"] = tests_script.Test("spawner:spawn", "spawner", "a.spawn", frozenset(), FAST)

    def call(self, name: str, budget: float, load: dict, then: dict | None = None,
             after: float = 0.0) -> "tests_script.Run":
        """load: what the meter sees; then: what it sees from `after` seconds on."""
        began = time.monotonic()
        meter = lambda: then if then is not None and time.monotonic() - began >= after else load  # noqa: E731
        clock = machine_load.Budget(budget, meter=meter)
        run = tests_script.Run(budget, dict(tests_script.LIMITS), clock=clock, tick=0.02)
        test = self.tests[name]
        self.result = run.call(self.folder, "sleeper", [test])[0][test.id]
        run.finish()
        return run

    def test_an_idle_machine_kills_it_when_the_wall_clock_spends_the_budget(self):
        run = self.call("long", 0.3, IDLE)
        self.assertTrue(run.over.is_set())
        self.assertEqual(self.result["result"], tests_script.TIMEOUT)
        self.assertGreaterEqual(run.clock.spent, 0.3)
        self.assertLess(run.clock.wall(), 1.5)  # at wall speed: x5 would take 1.5s
        self.assertRegex(run.clock.verdict(), r"^budget: [\d.]+s clean of 0\.3s spent in [\d.]+s wall; load by ")

    def test_under_load_the_same_run_is_not_killed_for_the_load_s_time(self):
        run = self.call("short", 0.7, BUSY)  # idle would kill it at 0.7s (it sleeps 0.8s); x5 leaves it 3.5s
        self.assertFalse(run.over.is_set(), run.clock.verdict())
        self.assertEqual(self.result["result"], "passed")
        self.assertGreater(run.clock.wall(), run.budget)  # past the budget's seconds on the wall clock
        self.assertIn("x5.00 (peak x5, cap 5)", run.clock.verdict())

    def test_load_rising_mid_run_keeps_it_alive(self):
        # idle alone would end it at 0.7s (it sleeps 0.8s, after python's start: over 2s on a busy machine); this
        # at 3.3s
        run = self.call("short", 0.7, IDLE, BUSY, 0.05)
        self.assertFalse(run.over.is_set(), run.clock.verdict())
        self.assertEqual(self.result["result"], "passed")
        self.assertGreater(run.clock.wall(), 0.7)

    def test_load_dropping_mid_run_spends_at_full_rate_and_kills_it(self):
        run = self.call("long", 0.3, BUSY, IDLE, 0.25)  # 0.05s clean under load, then wall speed: ends at ~0.5s
        self.assertTrue(run.over.is_set(), run.clock.verdict())
        self.assertEqual(self.result["result"], tests_script.TIMEOUT)
        self.assertLess(run.clock.wall(), 1.5)  # x5 all along would take 1.5s

    def test_the_run_s_short_processes_and_writes_are_its_own_work_not_load(self):
        """The real meter: the adapter's processes that start and end between two samples are the run's CPU (Job
        object, reaped children), its writes are no load; on an idle machine it is killed at the budget."""
        if machine_load.psutil is None:
            self.skipTest("no psutil")
        before = machine_load._tree_seconds()
        run = tests_script.Run(2.0, dict(tests_script.LIMITS))  # the real clock: Meter, a sample a second
        test = self.tests["spawn"]
        result = run.call(self.folder, "spawner", [test])[0][test.id]
        run.finish()
        own = machine_load._tree_seconds() - before  # a float: the job's or the reaped children's sum, never per pid
        burned = sum(float(x) for x in (self.adapters / "cpu.txt").read_text().split())
        verdict = run.clock.verdict()
        self.assertTrue(run.over.is_set(), verdict)
        self.assertEqual(result["result"], tests_script.TIMEOUT)
        self.assertGreater(burned, 0.2, "the adapter ran its processes")
        self.assertGreaterEqual(own, 0.8 * burned, f"ended processes are own CPU: {own:.2f}s of {burned:.2f}s")
        self.assertNotIn("disk", verdict)
        others = run.clock.seen["cpu"][0] / run.clock.wall()
        if others < 0.2:  # an idle machine by others (the hand-in may share it): killed at the budget's wall time
            self.assertLess(run.clock.wall(), 2.0 * 1.5, verdict)

    def test_no_adapter_starts_after_the_budget_is_spent(self):
        run = self.call("long", 0.3, IDLE)
        again = run.call(self.folder, "sleeper", [self.tests["short"]])[0][self.tests["short"].id]
        self.assertEqual(again["result"], tests_script.TIMEOUT)

    def test_the_time_between_the_run_and_the_filler_is_spent_before_it_picks(self):
        """The report after the selected tests (settle, record) is outside the run's window: the filler gets what is
        left after it, not more."""
        clock = Clock()
        run = tests_script.Run(10, dict(tests_script.LIMITS), clock=machine_load.Budget(10, meter=lambda: IDLE,
                                                                                         now=clock), tick=60)
        clock.t += 3
        run.finish()  # the selected tests: 3s
        clock.t += 4  # the report after them
        offered = []
        runs = types.SimpleNamespace(actuality=types.SimpleNamespace(of=lambda branch: {}), head="h")
        with mock.patch.object(tests_script, "dev_branch", return_value="main"), \
                mock.patch.object(tests_script, "pick", lambda *a: offered.append(a[4]) or []), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            self.assertIsNone(tests_script.fill([], runs, run, None))
        self.assertEqual(offered, [3.0])
        self.assertEqual(run.clock.wall(), 7.0)


class MigrationNoteTests(unittest.TestCase):
    """The unreleased migration note names the fix and its bump."""

    def test_the_clean_budget_migration_note(self):
        note = Path(__file__).resolve().parent.parent / "migrations/unreleased/task-201.md"
        text = note.read_text(encoding="utf-8-sig")
        self.assertTrue(text.startswith("bump: minor\n"), text[:30])
        self.assertIn("tests` 21", text)
        self.assertIn("matt-flow` 26", text)
        self.assertIn("bundle upgrade", text)
        self.assertIn("clean seconds", text)

    def test_the_psutil_migration_note(self):
        note = Path(__file__).resolve().parent.parent / "migrations/unreleased/task-7.md"
        text = note.read_text(encoding="utf-8-sig")
        self.assertTrue(text.startswith("bump: patch\n"), text[:30])
        self.assertIn("tests` 15", text)
        self.assertIn("bundle upgrade", text)
        self.assertIn("psutil is missing", text)
        self.assertIn("importable", text)


if __name__ == "__main__":
    unittest.main()
