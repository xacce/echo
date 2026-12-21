"""Per-test hang bounds (setting test_timeouts): matching, splitting adapter calls by bound, list, reporting and
auto-budget sizing."""
import json

from echo.testkit import TestCase
from fixture import TestsProject, logged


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

    def test_list_shows_a_tests_own_bound(self):
        self.local(configure={"tests": {"test_timeouts": {"fake:t1": 1800, "fake:t*": 900}}})
        self.commit("more.fake", "t1\nt2\n")
        text = self.run_tests("list").stdout
        by_id = {line.split()[0]: line for line in text.splitlines() if line and not line.startswith(("1 ", "4 "))}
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

    def test_auto_budget_uses_a_tests_own_bound_when_deep_performance_is_off(self):
        self.local(configure={"tests": {"test_deep_performance": False, "test_timeouts": {"fake:t1": 1800}}})
        self.commit("more.fake", "t1\nt2\n")
        r = self.run_tests("run", "--id", "fake:t1", "--id", "fake:t2", "--budget", "auto")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("budget auto: 2160s", r.stdout)  # 1800 + 300 + 60
