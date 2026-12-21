"""Per-test hang bounds (setting test_timeouts): matching, splitting adapter calls by bound, list, reporting and
auto-budget sizing."""
import io
import json
import random
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from echo.testkit import TestCase, module
from fixture import TestsProject, git, logged, scripts_api

engine = module("tests.engine")


class TimeoutTests(TestsProject, TestCase):
    tags = ("cpu-low", "disk-low")

    def test_a_bad_timeouts_setting_is_refused_with_its_key(self):
        self.local(configure={"tests": {"test_timeouts": {"fake:t1": -5}}})
        r = self.run_tests("list")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("test_timeouts.fake:t1", r.stderr)
        self.local(configure={"tests": {"test_timeouts": {"fake:t1": "soon"}}})
        r = self.run_tests("list")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("test_timeouts.fake:t1", r.stderr)

    def test_tests_with_the_same_bound_run_in_one_call_and_others_are_split_by_bound(self):
        self.local(configure={"tests": {"test_timeouts": {
            "fake:t1": 1800,      # exact id over the glob
            "fake:t*": 900,
            "fake:t2": 1200,      # exact id
            "fake:t3*": 600,      # longer glob than fake:t*
            "fake:s*": 0,         # no bound for those
        }}})
        self.commit("more.fake", "t1\nt2\nt3\ns1\ns2\n")
        log = self.tmp / "timeouts.log"
        r = self.run_tests("run", FAKE_TIMEOUT_LOG=str(log))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = [line.split() for line in logged(log)]
        got = {i: call[0] for call in calls for i in call[1:]}
        self.assertEqual(got, {"b1": "300", "t1": "1800", "t2": "1200", "t3": "600", "s1": "0", "s2": "0"})
        self.assertTrue(any(call[1:] == ["s1", "s2"] for call in calls), calls)

    def test_a_test_with_its_own_bound_and_a_common_one_of_a_group_run_in_two_calls(self):
        self.local(configure={"tests": {"test_timeouts": {"fake:t1": 50}}})
        self.commit("more.fake", "t1 group=G\nt2 group=G\n")
        log = self.tmp / "timeouts.log"
        r = self.run_tests("run", FAKE_TIMEOUT_LOG=str(log))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = [line.split() for line in logged(log)]
        t1 = [call for call in calls if "t1" in call[1:]]
        t2 = [call for call in calls if "t2" in call[1:]]
        self.assertEqual((len(t1), t1[0][0], len(t2), t2[0][0]), (1, "50", 1, "300"))
        self.assertNotIn("t2", t1[0][1:])
        self.assertNotIn("t1", t2[0][1:])

    def test_without_test_timeouts_calls_are_as_before(self):
        self.commit("more.fake", "t1\nt2 exclusive\nt3\n")
        log = self.tmp / "timeouts.log"
        r = self.run_tests("run", FAKE_TIMEOUT_LOG=str(log))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([line.split() for line in logged(log)],
                         [["300", "b1", "t1", "t3"], ["300", "t2"]])

    def test_list_shows_a_tests_own_bound(self):
        self.local(configure={"tests": {"test_timeouts": {"fake:t1": 1800, "fake:t*": 900}}})
        self.commit("more.fake", "t1\nt2\n")
        text = self.run_tests("list").stdout
        by_id = {line.split()[0]: line for line in text.splitlines() if line}
        self.assertIn("its bound 1800 s", by_id["fake:t1"])
        self.assertIn("its bound 900 s", by_id["fake:t2"])
        self.assertNotIn("its bound", by_id["fake:b1"])
        rows = {row["id"]: row for row in json.loads(self.run_tests("list", "--json").stdout)}
        self.assertEqual((rows["fake:t1"]["bound"], rows["fake:t2"]["bound"]), (1800.0, 900.0))
        self.assertNotIn("bound", rows["fake:b1"])

    def test_a_test_stopped_at_its_own_bound_says_so(self):
        self.local(configure={"tests": {"test_timeouts": {"fake:t1": 1800}}})
        self.commit("more.fake", "t1\nt2\n")
        r = self.run_tests("run", "--id", "fake:t1", FAKE_TIMEOUT="t1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("timeout: fake:t1 (its bound 1800 s)", r.stdout)
        r = self.run_tests("run", "--id", "fake:t2", FAKE_TIMEOUT="t2")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("timeout: fake:t2", r.stdout)
        self.assertNotIn("its bound", r.stdout)
        check = self.run_tests("check")
        self.assertEqual(check.returncode, 1)
        self.assertIn("fake:t1: timeout (its bound 1800 s)", check.stdout)

    def test_auto_budget_uses_and_sums_tests_own_bounds_when_deep_performance_is_off(self):
        self.local(configure={"tests": {
            "test_deep_performance": False,
            "test_timeouts": {"fake:t1": 1800, "fake:t2": 900},
        }})
        self.commit("more.fake", "t1\nt2\nt3\n")
        r = self.run_tests("run", "--id", "fake:t1", "--id", "fake:t2", "--id", "fake:t3", "--budget", "auto")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("budget auto: 3060s", r.stdout)  # 1800 + 900 + 300 + 60

    def test_check_uses_the_journal_bound_not_the_current_setting(self):
        self.local(configure={"tests": {"test_timeouts": {"fake:t1": 10}}})
        self.commit("more.fake", "t1\n")
        r = self.run_tests("run", "--id", "fake:t1", FAKE_TIMEOUT="t1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.local(configure={"tests": {"test_timeouts": {"fake:t1": 0}}})  # ignored by the proof: same code
        check = self.run_tests("check")
        self.assertEqual(check.returncode, 1)
        self.assertIn("fake:t1: timeout (its bound 10 s)", check.stdout)
        self.assertNotIn("its bound 0 s", check.stdout)

    def test_check_leaves_the_bound_out_for_an_old_journal_record(self):
        self.local(configure={"tests": {"test_timeouts": {"fake:t1": 10}}})
        self.commit("more.fake", "t1\n")
        head = git(self.repo, "rev-parse", "HEAD")
        journal = self.journal()
        journal.mkdir(parents=True, exist_ok=True)
        (journal / "runs.jsonl").write_text(
            json.dumps({"test": "fake:t1", "commit": head, "result": "timeout", "seconds": 10.0}) + "\n",
            encoding="utf-8")
        check = self.run_tests("check")
        self.assertEqual(check.returncode, 1)
        self.assertIn("  fake:t1: timeout\n", check.stdout)
        self.assertNotIn("its bound", check.stdout)

    def test_check_excused_timeout_also_uses_the_journal_bound(self):
        self.local(configure={"tests": {"test_timeouts": {"fake:t1": 10}}})
        self.commit("more.fake", "t1\n")
        r = self.run_tests("run", "--id", "fake:t1", "--id", "fake:b1", FAKE_TIMEOUT="t1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        head = git(self.repo, "rev-parse", "HEAD")
        start = git(self.repo, "merge-base", "origin/main", "HEAD")
        excuse = json.dumps({"head": head, "start": start, "tests": {"fake:t1": "red at the start too"}})
        check = self.run_tests("check", ECHO_TESTS_EXCUSED=excuse)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertIn("  fake:t1: timeout (its bound 10 s); red at the start too", check.stdout)


class TimeoutKillTests(unittest.TestCase):
    tags = ("cpu-low",)

    def test_the_outer_kill_follows_the_calls_bound(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "slow.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
            t = engine.Test("slow:a", "slow", "f.slow", frozenset())
            slow = engine.Adapter("slow", "local", "slow", "local:slow")
            started = time.monotonic()
            with mock.patch.multiple(engine, API=scripts_api(root), KNOWN={"slow": slow}, RUN_MARGIN=0.05):
                results, _ = engine.Run(None, dict(engine.LIMITS), timeout=300.0,
                                        timeouts={"slow:a": 0.2}).call(root, "slow", [t])
            elapsed = time.monotonic() - started
        self.assertEqual((results[t.id]["result"], results[t.id]["hard"]), ("timeout", True))
        self.assertEqual(results[t.id]["bound"], 0.2)
        # the call's own bound (0.2 + 0.05) killed it: far under the script's 30 s and test_timeout 300 + margin
        # (with room for a spawn and a kill on a loaded machine)
        self.assertLess(elapsed, 10)

    def test_auto_budget_counts_group_setup_for_each_bound_call_and_keeps_per_call_setups(self):
        tests = [engine.Test(f"fake:{tid}", "fake", "f", frozenset(), engine.Speed("fast", 0.1, 5), "G")
                 for tid in "abc"]
        cfg = {"test_deep_performance": False, "test_timeout": 300,
               "test_timeouts": {"fake:a": 2, "fake:b": 3, "fake:c": 4}}
        with mock.patch.object(engine, "settings", lambda: cfg):
            runs = types.SimpleNamespace(by_group={"fake:G": {
                "group": "fake:G", "wall": 40.3, "tests": 0.3, "count": 3, "setup": 40.0}})
            self.assertEqual(engine.sized(tests, runs, engine.LIMITS), 189.0)  # 2+3+4 + 3x40 + 60
            walls = {}
            for bound in (2.0, 3.0, 4.0):
                engine.add_walls(walls, {"fake:G": {"seconds": 40.1, "setup": 40.0, "setups": [40.0]}})
            results = {t.id: {"result": "passed", "seconds": 0.1} for t in tests}
            (cost,) = engine.group_costs(results, tests, walls)
            self.assertEqual(cost["setups"], [40.0, 40.0, 40.0])
            runs.by_group = {"fake:G": cost}
            self.assertEqual(engine.sized(tests, runs, engine.LIMITS), 189.0)  # set-ups per call, not 3 x total

    def test_filler_lines_counts_a_hard_timeout_as_ran_and_names_its_bound(self):
        results = {"fake:a": {"result": "timeout", "hard": True, "bound": 2.0}}
        self.assertEqual(engine.filler_lines("c0ffee", ["fake:a"], results), [
            "filler at c0ffee: 1 ran, 1 to fix (never red)",
            "  timeout: fake:a (its bound 2 s)"])

    def test_group_costs_estimates_missing_setup_per_call_from_wall_and_test_times(self):
        tests = [engine.Test(f"fake:{tid}", "fake", "f", frozenset(), engine.Speed("fast", 0.1, 5), "G")
                 for tid in "abc"]
        walls = {}
        for _ in range(3):
            engine.add_walls(walls, {"fake:G": {
                "seconds": 41.0, "setup": None,
                "calls": [{"wall": 41.0, "tests": 1.0, "setup": None}]}})
        results = {t.id: {"result": "passed", "seconds": 1.0} for t in tests}
        (cost,) = engine.group_costs(results, tests, walls)
        self.assertEqual((cost["wall"], cost["tests"], cost["setup"], cost["setups"]),
                         (123.0, 3.0, None, [40.0, 40.0, 40.0]))
        cfg = {"test_deep_performance": False, "test_timeout": 300,
               "test_timeouts": {"fake:a": 2, "fake:b": 3, "fake:c": 4}}
        runs = types.SimpleNamespace(by_group={"fake:G": cost})
        with mock.patch.object(engine, "settings", lambda: cfg):
            self.assertEqual(engine.sized(tests, runs, engine.LIMITS), 189.0)  # not 9 + 3x120 + 60

    def test_pick_charges_setup_for_each_distinct_bound_call_of_a_group(self):
        tests = [engine.Test("fake:a", "fake", "f", frozenset(), engine.Speed("fast", 0.1, 5), "G"),
                 engine.Test("fake:b", "fake", "f", frozenset(), engine.Speed("fast", 0.1, 5), "G"),
                 *[engine.Test(f"fake:{tid}", "fake", "f", frozenset(), engine.Speed("fast", 0.1, 5))
                   for tid in "xyz"]]
        bounds = {"fake:a": 2, "fake:b": 3, "fake:x": 1, "fake:y": 1, "fake:z": 1}
        prep = lambda t: 2.0 if t.group == "G" else 0.0  # noqa: E731
        actual = {"fake:a": 0.1, "fake:b": 0.15, "fake:x": 0.2, "fake:y": 0.3, "fake:z": 0.4}
        got = engine.pick(tests, actual, lambda t: 1.0, prep, 6.0, random.Random(0), lambda t: bounds[t.id])
        self.assertNotIn("fake:b", [t.id for t in got])  # its own bound needs another 2s setup
        self.assertEqual([t.id for t in got], ["fake:a", "fake:x", "fake:y", "fake:z"])

    def test_pick_treats_each_exclusive_test_as_its_own_call(self):
        tests = [engine.Test(f"fake:{tid}", "fake", "f", frozenset(), engine.Speed("fast", 0.1, 5), "G")
                 for tid in "abc"]
        tests.append(engine.Test("fake:d", "fake", "f", frozenset({"exclusive"}), engine.Speed("fast", 0.1, 5), "G"))
        obs = {t.id: 0.1 + i * 0.1 for i, t in enumerate(tests)}
        got = engine.pick(tests, obs, lambda t: 1.0, lambda t: 40.0 if t.group == "G" else 0.0, 50.0,
                          random.Random(0), lambda t: 10.0)
        self.assertEqual([t.id for t in got], ["fake:a", "fake:b", "fake:c"])  # d needs a second 40s call

    def test_fill_window_charges_setup_for_each_bound_call_of_the_picked_group(self):
        tests = [engine.Test(f"fake:{tid}", "fake", "f", frozenset(), engine.Speed("fast", 0.1, 5), "G")
                 for tid in "abc"]
        runs = types.SimpleNamespace(
            by_group={"fake:G": {"group": "fake:G", "wall": 123.0, "tests": 3.0, "count": 3,
                                 "setup": 40.0, "setups": [40.0]}},
            by_test={t.id: [{"seconds": 1.0}] for t in tests}, head="h",
            actuality=types.SimpleNamespace(of=lambda branch: {}))
        run = engine.Run(None, dict(engine.LIMITS), timeout=300.0, timeouts={"fake:a": 2, "fake:b": 3, "fake:c": 4})
        seen = {}

        def execute(picked, r, window, clean):
            seen["window"] = window
            return {t.id: {"result": "passed", "seconds": 1.0} for t in picked}, {}
        with mock.patch.multiple(engine, dev_branch=lambda: "main", pick=lambda *a: tests, execute=execute,
                                 keep_run=lambda *a: None, filler_lines=lambda *a: []), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            engine.fill([], runs, run, random.Random(0))
        self.assertEqual(seen["window"].budget, 123.0)  # 3x1s tests + 3 calls x 40s setup, not 43s

    def test_confirmed_keeps_a_solo_hard_timeout_with_its_bound(self):
        hard = {"result": "timeout", "hard": True, "bound": 2.0}
        self.assertEqual(engine.confirmed({"result": "failed", "seconds": 1.0}, hard, True),
                         {**hard, "shuffled": "failed"})
        too_slow = {"result": "too-slow", "seconds": 9.0, "limit": 5.0, "multiplier": 1.0}
        self.assertEqual(engine.confirmed(too_slow, hard, True), {**hard, "shuffled": "too-slow"})
        self.assertEqual(engine.confirmed(too_slow, {"result": "timeout"}, True),
                         {"result": "timeout", "unconfirmed": "too-slow"})
