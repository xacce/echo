import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.test_machine_load import tests_script

LIMITS = dict(tests_script.LIMITS)


def rec(seconds: float, result: str = "passed", multiplier: float | None = None) -> dict:
    return {"result": result, "seconds": seconds, **({"multiplier": multiplier} if multiplier else {})}


class MeasureTests(unittest.TestCase):
    """A test's speed: the median of its last 5 load-adjusted measured times, by the limits."""

    def test_a_test_without_a_measured_run_is_new(self):
        speed = tests_script.measure([rec(1, "failed"), rec(1, "skipped"), {"result": "missing"}], LIMITS)
        self.assertEqual((speed.name, speed.runs), (None, 0))
        self.assertEqual(speed.text(), "new (no time yet)")

    def test_the_median_of_the_last_five_picks_the_speed(self):
        self.assertEqual(tests_script.measure([rec(0.1), rec(4), rec(0.2)], LIMITS).name, "fast")
        speed = tests_script.measure([rec(0.1)] * 3 + [rec(2), rec(3, "too-slow"), rec(4), rec(1, "failed")], LIMITS)
        self.assertEqual((speed.name, speed.median, speed.runs), ("medium", 2.0, 5))
        self.assertEqual(tests_script.measure([rec(1), rec(20)], LIMITS).text(), "fast (1.00s, median of 2)")
        self.assertEqual(tests_script.measure([rec(999)], LIMITS).name, "very-slow")  # over every limit

    def test_one_slow_outlier_does_not_move_a_test(self):
        self.assertEqual(tests_script.measure([rec(1.0), rec(10, "too-slow")], LIMITS).name, "fast")  # even count
        self.assertEqual(tests_script.measure([rec(0.1)] * 4 + [rec(100, "too-slow")], LIMITS).name, "fast")

    def test_times_are_adjusted_by_the_load(self):
        self.assertEqual(tests_script.measure([rec(2.8, multiplier=2.0)], LIMITS).name, "fast")
        self.assertEqual(tests_script.measure([rec(2.8, multiplier=1.0)], LIMITS).name, "medium")

    def test_configured_limits_move_the_bounds(self):
        self.assertEqual(tests_script.measure([rec(2)], {**LIMITS, "fast": 3}).name, "fast")


class TestTagsTests(unittest.TestCase):
    def test_speed_tags_are_dropped_and_linted(self):
        t = tests_script.Test("fake:t1", "fake", "a.fake", frozenset({"slow", "fast", "exclusive"}))
        self.assertEqual(t.tags, {"exclusive"})
        self.assertEqual(t.problems(), [])
        self.assertEqual(t.lint(), ["speed tag fast, slow: speed is measured from the test's runs, never tagged; "
                                    "remove it"])
        self.assertEqual(t.limit(LIMITS), 150.0)  # new: very-slow
        self.assertNotIn("fast", t.effective_tags())
        self.assertIn("very-slow", t.effective_tags())  # selects as very-slow until its first run
        self.assertNotIn("very-slow", t.effective_tags(own=True))  # but not as its task's own test
        t.speed = tests_script.Speed("medium", 3.0, 2)
        self.assertEqual(t.limit(LIMITS), 5.0)
        self.assertIn("medium", t.effective_tags())


class SettleTests(unittest.TestCase):
    """After a run: each result's speed with it; a move to a slower speed is no red."""

    def settle(self, history: list[dict], result: dict) -> tuple[list, dict]:
        t = tests_script.Test("fake:t1", "fake", "a.fake", frozenset())
        t.speed = tests_script.measure(history, LIMITS)
        runs = SimpleNamespace(by_test={"fake:t1": history})
        results = {"fake:t1": result}
        return tests_script.settle([t], runs, LIMITS, results), results["fake:t1"]

    def test_too_slow_that_moves_the_median_passes(self):
        moved, r = self.settle([rec(0.1), rec(2, "too-slow")], {**rec(2, "too-slow"), "multiplier": 1.0})
        self.assertEqual(r["result"], "passed")
        self.assertEqual((r["moved"], r["speed"]), ("fast", "medium"))
        self.assertEqual([(t.id, b.name, a.name) for t, b, a in moved], [("fake:t1", "fast", "medium")])

    def test_too_slow_that_keeps_the_median_stays_red(self):
        moved, r = self.settle([rec(0.1), rec(0.1)], {**rec(2, "too-slow"), "multiplier": 1.0})
        self.assertEqual((moved, r["result"], r["speed"]), ([], "too-slow", "fast"))

    def test_a_faster_median_moves_without_a_task(self):
        moved, r = self.settle([rec(3), rec(3)], {**rec(0.1), "multiplier": 1.0})
        self.assertEqual((moved, r["result"], r["speed"]), ([], "passed", "medium"))
        moved, r = self.settle([rec(3), rec(3), rec(0.1)], {**rec(0.1), "multiplier": 1.0})  # medium -> fast
        self.assertEqual((moved, r["speed"]), ([], "fast"))

    def test_one_outlier_of_an_even_history_stays_red_and_does_not_move(self):
        moved, r = self.settle([rec(1.0)], {**rec(10, "too-slow"), "multiplier": 1.0})
        self.assertEqual((moved, r["result"], r["speed"]), ([], "too-slow", "fast"))

    def test_a_failure_measures_nothing(self):
        moved, r = self.settle([rec(0.1)], {**rec(9, "failed"), "multiplier": 1.0})
        self.assertEqual((moved, r["result"]), ([], "failed"))
        self.assertNotIn("speed", r)


class LockTests(unittest.TestCase):
    """The lock that keeps runs in several slots from making the same draft twice."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "echo-tests" / "faster.lock"

    def test_a_held_lock_makes_the_other_wait_then_give_up(self):
        with tests_script.locked(self.path):
            start = time.monotonic()
            with self.assertRaisesRegex(tests_script.TestsError, "held by another run"):
                with tests_script.locked(self.path, wait=0.3):
                    pass
            self.assertGreaterEqual(time.monotonic() - start, 0.3)
        with tests_script.locked(self.path, wait=0.3):  # given back
            pass

    def test_holders_take_turns(self):
        counter = self.path.parent / "counter"
        self.path.parent.mkdir(parents=True)
        counter.write_text("0")

        def add():
            for _ in range(10):
                with tests_script.locked(self.path, wait=10):
                    n = int(counter.read_text())
                    time.sleep(0.005)
                    counter.write_text(str(n + 1))
        workers = [threading.Thread(target=add) for _ in range(2)]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        self.assertEqual(counter.read_text(), "20")  # no lost update: never two inside

    def test_a_killed_holder_leaves_nothing_to_take_over(self):
        holder = subprocess.Popen([sys.executable, "-c", (
            "import importlib.util, sys, time; from pathlib import Path\n"
            f"spec = importlib.util.spec_from_file_location('t', {str(tests_script.__file__)!r})\n"
            "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
            f"held = m.locked(Path({str(self.path)!r})); held.__enter__()\n"  # kept: a dropped one unlocks
            "print('held', flush=True); time.sleep(60)\n")], stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        with self.assertRaises(tests_script.TestsError):
            with tests_script.locked(self.path, wait=0.2):
                pass
        holder.kill()
        holder.wait()
        with tests_script.locked(self.path, wait=5):  # the OS freed it; the file itself stays
            self.assertTrue(self.path.exists())


if __name__ == "__main__":
    unittest.main()
