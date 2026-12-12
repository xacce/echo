"""tests.engine: actuality per branch, the filler (its lines, the run alone that confirms, the pick)."""
import json
import random
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from echo.stores import Store
from echo.testkit import module

script = module("tests.engine")


def make(tid: str, group: str = "", speed: str | None = "fast") -> "script.Test":
    return script.Test(f"fake:{tid}", "fake", "f.fake", frozenset(), script.Speed(speed, 0.1, 5) if speed else None,
                       group)


class ActualityTests(unittest.TestCase):
    """Actuality per branch: a finished run sets 1; a merge takes the higher; only merges into dev decay."""

    def test_a_finished_run_sets_one_on_its_branch_only(self):
        data: dict = {}
        script.ran(data, "task/1", ["fake:a", "fake:b"])
        self.assertEqual(data["task/1"], {"tests": {"fake:a": 1.0, "fake:b": 1.0}, "ran": ["fake:a", "fake:b"]})
        self.assertNotIn("dev", data)

    def test_a_merge_into_dev_takes_the_higher_then_decays_what_did_not_run(self):
        data = {"dev": {"tests": {"fake:a": 0.5, "fake:b": 0.75, "fake:c": 0.05, "fake:d": 0.0}, "ran": []}}
        script.ran(data, "chain", ["fake:a"])
        decayed = script.merge(data, "chain", "dev", script.DECAY)
        self.assertEqual(data["dev"]["tests"], {"fake:a": 1.0, "fake:b": 0.65, "fake:c": 0.0, "fake:d": 0.0})
        self.assertEqual(decayed, 2)  # d was at the floor already
        self.assertNotIn("chain", data)  # handed in: the next merge counts only new runs

    def test_conflicts_decay_twice_as_much(self):
        data = {"dev": {"tests": {"fake:b": 0.75}}}
        script.merge(data, "chain", "dev", script.DECAY_CONFLICTS)
        self.assertEqual(data["dev"]["tests"]["fake:b"], 0.55)

    def test_ten_merges_without_a_run_take_a_test_to_zero_and_no_lower(self):
        data = {"dev": {"tests": {"fake:a": 1.0}}}
        for i in range(12):
            script.merge(data, f"chain/{i}", "dev", script.DECAY)
        self.assertEqual(data["dev"]["tests"]["fake:a"], 0.0)

    def test_a_merge_elsewhere_never_decays_and_hands_the_runs_on(self):
        data = {"chain": {"tests": {"fake:b": 0.4, "fake:c": 1.0}, "ran": ["fake:c"]}}
        script.ran(data, "task/1", ["fake:a"])
        self.assertEqual(script.merge(data, "task/1", "chain", 0.0), 0)
        self.assertEqual(data["chain"], {"tests": {"fake:b": 0.4, "fake:c": 1.0, "fake:a": 1.0},
                                         "ran": ["fake:a", "fake:c"]})
        self.assertNotIn("task/1", data)  # handed in: a branch name used again starts at 0
        data["dev"] = {"tests": {"fake:d": 0.5}}
        script.merge(data, "chain", "dev", script.DECAY)  # a task's run counts for its chain's merge into dev
        self.assertEqual(data["dev"]["tests"], {"fake:d": 0.4, "fake:a": 1.0, "fake:c": 1.0})  # b never ran there

    def test_a_merge_again_without_runs_raises_nothing(self):
        """A long-lived branch merged again: its old values were handed in, they never come back."""
        data: dict = {}
        script.ran(data, "chain", ["fake:a", "fake:b"])
        script.merge(data, "chain", "dev", script.DECAY)
        for i in range(3):
            script.merge(data, f"task/{i}", "dev", script.DECAY)
        self.assertEqual(data["dev"]["tests"], {"fake:a": 0.7, "fake:b": 0.7})
        script.ran(data, "chain", ["fake:c"])
        script.merge(data, "chain", "dev", script.DECAY)
        self.assertEqual(data["dev"]["tests"], {"fake:a": 0.6, "fake:b": 0.6, "fake:c": 1.0})

    def test_a_branch_synced_from_dev_carries_none_of_its_values_back(self):
        data = {"dev": {"tests": {"fake:a": 1.0, "fake:b": 0.3}, "ran": ["fake:a"]}}
        script.merge(data, "dev", "chain", 0.0, keep=True)  # dev merged into the chain to bring it up to date
        script.merge(data, "dev", "dev2", 0.0, keep=True)
        self.assertEqual(data["dev"], {"tests": {"fake:a": 1.0, "fake:b": 0.3}, "ran": []})  # dev lives on
        self.assertEqual(data["chain"]["ran"], [])  # dev's runs are not the chain's
        script.merge(data, "chain", "dev", script.DECAY)
        self.assertEqual(data["dev"]["tests"], {"fake:a": 0.9, "fake:b": 0.2})  # nothing ran on the chain

    def test_the_branch_runs_after_a_merge_count_for_the_next_one(self):
        data: dict = {}
        script.ran(data, "chain", ["fake:a", "fake:b"])
        script.merge(data, "chain", "dev", script.DECAY)
        script.ran(data, "chain", ["fake:b"])
        script.merge(data, "chain", "dev", script.DECAY)
        self.assertEqual(data["dev"]["tests"], {"fake:a": 0.9, "fake:b": 1.0})

    def test_branches_do_not_see_each_other_until_merged(self):
        store = {}
        script.ran(store, "task/1", ["fake:a"])
        script.ran(store, "task/2", ["fake:b"])
        self.assertEqual(store["task/1"]["tests"], {"fake:a": 1.0})
        self.assertEqual(store["task/2"]["tests"], {"fake:b": 1.0})
        script.merge(store, "task/1", "dev", script.DECAY)
        self.assertEqual(store["dev"]["tests"], {"fake:a": 1.0})
        self.assertEqual(store["task/2"]["tests"], {"fake:b": 1.0})  # dev's gain is not task/2's

    def test_the_shared_journal_skips_what_another_bundle_version_wrote(self):
        """runs.jsonl is shared by every worktree of the clone; another branch's tests unit may write other records."""
        run = {"test": "fake:a", "commit": "c1", "result": "passed", "seconds": 0.1}
        self.assertEqual(script.journal_record(json.dumps(run)), run)
        for line in ('{"adapter": "python", "group": "G", "commit": "c1", "wall": 1.0}', '{"test": "fake:a"}',
                     '{"test": 3, "commit": "c1", "result": "passed"}', "[1]", '{"test": "fake:a", "comm', ""):
            self.assertIsNone(script.journal_record(line), line)

    def test_a_branch_merged_into_itself_is_refused(self):
        with self.assertRaises(script.TestsError):
            script.merge({}, "dev", "dev", script.DECAY)

    def test_the_file_survives_garbage_and_is_kept_under_a_lock(self):
        with tempfile.TemporaryDirectory() as d:
            store = script.Actuality(Store("tests", "journal", {"format": 1}, Path(d)).open())
            self.assertEqual(store.of("dev"), {})  # no file: every test at 0
            store.path.write_text("{torn", encoding="utf-8")
            self.assertEqual(store.read(), {})
            store.path.write_text(json.dumps({"dev": {"tests": {"fake:a": "x", "fake:b": 7, "fake:c": 0.5}},
                                              "bad": 3}), encoding="utf-8")
            self.assertEqual(store.of("dev"), {"fake:a": 0.0, "fake:b": 1.0, "fake:c": 0.5})
            store.finished("", ["fake:a"])  # a detached HEAD: no branch, nothing kept
            store.finished("task/1", ["fake:a"])
            self.assertEqual(store.merged("task/1", "dev", script.DECAY), (1, 2))  # a handed in; b and c decayed
            self.assertEqual(store.of("dev"), {"fake:a": 1.0, "fake:b": 0.9, "fake:c": 0.4})


class FillerLinesTests(unittest.TestCase):
    """The filler's section: a header with the commit and counts, a line per test to fix."""

    def test_the_section_names_each_test_to_fix(self):
        results = {"fake:a": {"result": "passed", "seconds": 0.1},
                   "fake:b": {"result": "failed"},
                   "fake:c": {"result": "passed", "shuffled": "failed", "order_dependent": True},
                   "fake:d": {"result": "too-slow", "seconds": 6.0, "limit": 5.0, "multiplier": 1.0},
                   "fake:e": {"result": "timeout"}}
        self.assertEqual(script.filler_lines("c0ffee", list(results), results), [
            "filler at c0ffee: 4 ran, 3 to fix, 1 not run: the window ended (actuality kept) (never red)",
            "  failed: fake:b",
            "  order-dependent: fake:c (failed in the shuffled order, passed alone)",
            "  too-slow: fake:d (6.0s > 5s)"])

    def test_a_flaky_one_and_a_too_slow_left_unconfirmed(self):
        results = {"fake:a": {"result": "passed", "shuffled": "failed", "flaky": True},
                   "fake:b": {"result": "timeout", "unconfirmed": "too-slow"},
                   "fake:c": {"result": "timeout"}}
        self.assertEqual(script.filler_lines("c0ffee", list(results), results), [
            "filler at c0ffee: 1 ran, 1 to fix, 1 not run: the window ended (actuality kept), 1 too-slow not confirmed"
            " alone: the window ended (not recorded, actuality kept) (never red)",
            "  flaky: fake:a (failed with the others, passed alone; its runner ignores the order)"])

    def test_a_clean_fill_says_so(self):
        results = {"fake:a": {"result": "passed"}, "fake:b": {"result": "skipped"}}
        self.assertEqual(script.filler_lines("c0ffee", list(results), results),
                         ["filler at c0ffee: 2 ran, all passed (never red)"])


class ConfirmedTests(unittest.TestCase):
    """A failed or too-slow filler test runs again alone; that run counts, and only a confirmed too-slow is kept."""

    SLOW = {"result": "too-slow", "seconds": 9.0, "limit": 5.0, "multiplier": 1.9}

    def test_the_run_alone_is_what_counts(self):
        alone = {"result": "passed", "seconds": 2.0, "multiplier": 1.0}
        self.assertEqual(script.confirmed(self.SLOW, alone, True), {**alone, "shuffled": "too-slow"})
        again = {"result": "too-slow", "seconds": 6.0, "limit": 5.0, "multiplier": 1.0}
        self.assertEqual(script.confirmed(self.SLOW, again, True), {**again, "shuffled": "too-slow"})

    def test_failed_then_passed_alone_is_order_dependent_only_where_the_order_was_kept(self):
        alone = {"result": "passed", "seconds": 0.1}
        self.assertTrue(script.confirmed({"result": "failed"}, alone, True)["order_dependent"])
        got = script.confirmed({"result": "failed"}, alone, False)
        self.assertEqual((got.get("flaky"), got.get("order_dependent")), (True, None))

    def test_without_a_run_alone_a_failure_stays_without_a_verdict(self):
        for again in (None, {"result": "timeout"}):
            self.assertEqual(script.confirmed({"result": "failed", "seconds": 1.0}, again, True),
                             {"result": "failed", "seconds": 1.0})

    def test_a_too_slow_the_window_left_unconfirmed_is_not_recorded_nor_listed(self):
        """The window ended before the run alone: the shuffled window's too-slow is load noise until confirmed."""
        results = {"fake:a": script.confirmed(self.SLOW, None, True),
                   "fake:b": script.confirmed(self.SLOW, {"result": "timeout"}, True),
                   "fake:c": {"result": "passed", "seconds": 0.1}}
        appended, finished = [], []
        runs = types.SimpleNamespace(append=appended.append, keep_groups=lambda *a: None,
                                     actuality=types.SimpleNamespace(finished=lambda b, ids: finished.extend(ids)))
        with mock.patch.object(script, "current_branch", return_value="task/1"):
            script.keep_run(runs, [make("a"), make("b"), make("c")], results, [])
        self.assertEqual(appended, [{"fake:c": {"result": "passed", "seconds": 0.1}}])
        self.assertEqual(finished, ["fake:c"])  # a and b keep their actuality
        self.assertEqual(script.settle([make("a"), make("b")], types.SimpleNamespace(by_test={}), {}, results), [])
        lines = script.filler_lines("c0ffee", list(results), results)
        self.assertNotIn("too-slow:", "\n".join(lines))
        self.assertIn("1 ran, all passed, 2 too-slow not confirmed alone", lines[0])


class PickTests(unittest.TestCase):
    """The filler's pick: lowest actuality on dev first, its group mates up to half the time left, at least 3."""

    def pick(self, tests, actual, left, cost=None, prep=None, seed=0):
        cost = cost or {}
        return [t.id[5:] for t in script.pick(tests, {f"fake:{k}": v for k, v in actual.items()},
                                              lambda t: cost.get(t.id[5:], 1.0), prep or (lambda t: 0.0), left,
                                              random.Random(seed))]

    def test_the_lowest_actuality_first_while_the_time_lasts(self):
        tests = [make(x) for x in "abcde"]
        self.assertEqual(self.pick(tests, {"a": 0.9, "b": 0.1, "c": 0.5, "d": 1.0, "e": 0.3}, 4.0),
                         ["b", "e", "c", "a"])

    def test_never_fewer_than_three_even_when_nothing_fits(self):
        tests = [make(x) for x in "abcd"]
        got = self.pick(tests, {"a": 0.1, "b": 0.2, "c": 0.3, "d": 0.4}, 0.0, cost={"a": 10, "b": 10, "c": 10})
        self.assertEqual(got, ["a", "b", "c"])

    def test_a_test_that_does_not_fit_is_passed_over_for_one_that_does(self):
        tests = [make(x) for x in "abcde"]
        got = self.pick(tests, {"a": 0.1, "b": 0.2, "c": 0.3, "d": 0.4, "e": 0.5}, 4.5, cost={"d": 9.0})
        self.assertEqual(got, ["a", "b", "c", "e"])

    def test_group_mates_follow_their_pick_up_to_half_the_time_left(self):
        tests = [make("g1", "G"), make("g2", "G"), make("g3", "G"), make("g4", "G"), make("x"), make("y")]
        actual = {"g1": 0.1, "g2": 0.8, "g3": 0.2, "g4": 0.3, "x": 0.15, "y": 0.5}
        # 9s: g1 leaves 8, half of it (4) for its mates, lowest first: g3, g4, g2 (3s); then x, y outside it
        self.assertEqual(self.pick(tests, actual, 9.0), ["g1", "g3", "g4", "g2", "x", "y"])
        # 5s: g1 leaves 4, mates get 2: g3, g4; g2 is passed over for good, though time is left after y
        self.assertEqual(self.pick(tests, actual, 5.0), ["g1", "g3", "g4", "x", "y"])

    def test_past_the_group_cap_the_next_pick_comes_from_another_group(self):
        tests = [make("g1", "G"), make("g2", "G"), make("g3", "G"), make("x"), make("y")]
        actual = {"g1": 0.1, "g2": 0.2, "g3": 0.3, "x": 0.7, "y": 0.8}
        # 4s: g1 leaves 3, half (1.5) holds g2 only; g3 ranks above x and y and time is left, yet it is passed over
        self.assertEqual(self.pick(tests, actual, 4.0), ["g1", "g2", "x", "y"])

    def test_a_lone_group_still_gives_three_past_its_cap(self):
        tests = [make(f"g{i}", "G") for i in range(5)]
        got = self.pick(tests, {f"g{i}": i / 10 for i in range(5)}, 0.0)
        self.assertEqual(got, ["g0", "g1", "g2"])  # nothing outside the group: its passed-over tests make up 3

    def test_the_group_preparation_counts_on_its_first_test(self):
        tests = [make("g1", "G"), make("g2", "G"), make("x")]
        prep = lambda t: 5.0 if t.group == "G" else 0.0  # noqa: E731
        got = self.pick(tests + [make("y"), make("z")], {"g1": 0.1, "g2": 0.15, "x": 0.2, "y": 0.3, "z": 0.4}, 8.0,
                        prep=prep)
        self.assertEqual(got, ["g1", "g2", "x"])  # g1 6s; g2 inside half of the 2s left; x the last second

    def test_ties_go_in_random_order(self):
        tests = [make(x) for x in "abcdefgh"]
        firsts = {self.pick(tests, {}, 1.0, seed=s)[0] for s in range(20)}
        self.assertGreater(len(firsts), 1)

    def test_the_pool_never_holds_selected_very_slow_new_or_unclassified_tests(self):
        bad = script.Test("fake:u", "fake", "f.fake", frozenset({"cpu-low", "cpu-high"}), script.Speed("fast", 0.1, 5))
        tests = [make("a"), make("b"), make("slow", speed="slow"), make("vs", speed="very-slow"),
                 make("new", speed=None), bad]
        got = script.filler_pool(tests, [tests[0]])
        self.assertEqual([t.id for t in got], ["fake:b", "fake:slow"])


if __name__ == "__main__":
    unittest.main()
