"""tests with test_deep_performance off (the unit's default): a speed is a statistic, never a verdict or a selection;
the hang bound (test_timeout) still holds."""
import json
import types
from unittest import mock

from echo.testkit import TestCase, module
from fixture import TestsProject

engine = module("tests.engine")


class DeepOffTests(TestsProject, TestCase):
    def setUp(self):
        super().setUp()
        self.local(configure={"tests": {"test_deep_performance": False}})

    def test_a_slow_test_passes_moves_no_speed_into_a_task_and_is_still_measured(self):
        self.commit("more.fake", "t1\n")
        self.assertEqual(self.run_tests("run").returncode, 0)  # 0.1s
        for name in ("a.txt", "b.txt", "c.txt"):  # 200s: over every limit, and the median moves to very-slow
            self.commit(name)
            r = self.run_tests("run", FAKE_SECONDS="t1=200")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertNotIn("too-slow", r.stdout)
            self.assertNotIn("slower:", r.stdout)
        self.assertEqual(json.loads(self.echo("tasks", "list", "--json").stdout or "[]"), [])  # no "make faster"
        self.assertIn("fake:t1  very-slow (200.00s, median of 4)", self.run_tests("list").stdout)  # shown
        self.assertEqual(self.run_tests("check").returncode, 0, self.run_tests("check").stdout)

    def test_a_speed_selects_nothing_and_a_new_test_is_never_hidden(self):
        self.commit("more.fake", "t1\nt2\nn1\n")
        self.assertEqual(self.run_tests("run", "--id", "fake:t1", "--id", "fake:t2",
                                        FAKE_SECONDS="t2=20").returncode, 0)  # t2 measured very-slow, n1 new

        def listed(*args: str, **env) -> list[str]:
            return sorted(l.split()[0] for l in self.run_tests("list", *args, **env).stdout.splitlines()[:-1])
        every = ["fake:b1", "fake:n1", "fake:t1", "fake:t2"]
        self.assertEqual(listed("--not", "slow", "--not", "very-slow"), every)
        self.assertEqual(listed(ECHO_TESTS_NOT="very-slow"), every)
        self.assertEqual(listed("--tag", "fast", "--not", "very-slow"), every)

    def test_the_filler_picks_very_slow_and_unmeasured_tests_too(self):
        fast = engine.Test("f:a", "f", "a", frozenset(), engine.Speed("fast", 0.1, 5))
        slow = engine.Test("f:b", "f", "b", frozenset(), engine.Speed("very-slow", 200.0, 5))
        new = engine.Test("f:c", "f", "c", frozenset())
        self.assertEqual([t.id for t in engine.filler_pool([fast, slow, new], [], by_speed=False)],
                         ["f:a", "f:b", "f:c"])
        self.assertEqual([t.id for t in engine.filler_pool([fast, slow, new], [])], ["f:a"])  # the flag on

    def test_a_run_off_judges_nothing_and_scales_nothing(self):
        t = engine.Test("f:a", "f", "a", frozenset(), engine.Speed("fast", 0.1, 5))
        run = engine.Run(None, dict(engine.LIMITS), cap=5.0, deep=False)
        got = run.judge(t, {"result": "passed", "seconds": 500.0, "load": {"cpu": 0.9, "own": 0.1, "disk": 0.0}})
        self.assertEqual(got["result"], "passed")
        self.assertNotIn("multiplier", got)

    def test_an_adapter_s_timeout_is_red_and_recorded_a_budget_kill_is_not(self):
        t = engine.Test("f:a", "f", "a", frozenset())
        recorded = []
        runs = types.SimpleNamespace(append=recorded.append, keep_groups=lambda *a: None,
                                     actuality=types.SimpleNamespace(finished=lambda b, ids: recorded.append(ids)))
        with mock.patch.object(engine, "current_branch", lambda: "main"):
            engine.keep_run(runs, [t], {"f:a": {"result": "timeout", "seconds": 300.0, "hard": True},
                                        "f:b": {"result": "timeout", "started": True}}, [])
        self.assertEqual(recorded, [{"f:a": {"result": "timeout", "seconds": 300.0, "hard": True}}, ["f:a"]])


class TaskSessionTests(TestsProject, TestCase):
    def test_an_agent_runs_only_the_tests_it_names(self):
        self.commit("more.fake", "t1\nt2\n")
        for args in ((), ("--task",), ("--tag", "cpu-low"), ("--id", "fake:t1", "--fill", "--budget", "9")):
            r = self.run_tests("run", *args, ECHO_TASK_SCOPE="7")
            self.assertEqual(r.returncode, 2, (args, r.stdout + r.stderr))
            self.assertIn("only the tests you fix, by --id", r.stderr)
        r = self.run_tests("run", "--id", "fake:t1", ECHO_TASK_SCOPE="7")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran(), ["t1"])
