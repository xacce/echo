"""Tests marked red on purpose (`tests red`, the git store tests:marks): a run and the PR's check expect them red;
passed is a failure; the filler never picks them."""
import json
import types

from echo.testkit import TestCase, module
from fixture import TestsProject, git

MARKS = "_echo/data/tests/marks/red.json"


class RedMarkTests(TestsProject, TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.commit("more.fake", "t1\nt2\n")

    def mark(self, *ids: str) -> None:
        r = self.run_tests("red", "add", *ids, "--why", "the parser comes in the next task")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"marked red: {len(ids)} test(s) in {MARKS}; commit it", r.stdout)
        git(self.repo, "add", "_echo/data/tests/marks")
        git(self.repo, "commit", "-q", "-m", "marks")

    def test_a_marked_test_is_expected_red(self):
        self.mark("fake:t1")
        r = self.run_tests("run", FAKE_FAIL="t1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("red as marked: fake:t1 (failed; the parser comes in the next task)", r.stdout)
        self.assertNotIn("failed: fake:t1", r.stdout)
        self.assertEqual(self.run_tests("check").returncode, 0)  # the PR's check: red as expected
        r = self.run_tests("run", FAKE_FAIL="t1")  # red on this code already: settled, not run again
        self.assertIn("already passed on this code (1 of them red as marked)", r.stdout)

    def test_a_marked_test_that_passes_fails(self):
        self.mark("fake:t1")
        r = self.run_tests("run")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("failed: fake:t1 (marked red, but it passed", r.stdout)
        self.assertIn("1 failed or not run", r.stdout)
        check = self.run_tests("check")
        self.assertEqual(check.returncode, 1)
        self.assertIn("fake:t1: passed, but marked red", check.stdout)

    def test_a_marked_test_that_times_out_fails(self):
        """A timeout proves nothing: a marked test that times out is a failure, not its expected red."""
        self.mark("fake:t1")
        r = self.run_tests("run", "--id", "fake:t1", FAKE_TIMEOUT="t1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("timeout: fake:t1 (marked red but timed out: it proves nothing; make it fail within "
                      "test_timeout)", r.stdout)
        self.assertIn("1 failed or not run", r.stdout)
        self.assertNotIn("red as marked", r.stdout)
        check = self.run_tests("check")
        self.assertEqual(check.returncode, 1)
        self.assertIn("fake:t1: timeout (marked red but timed out: it proves nothing; make it fail within "
                      "test_timeout)", check.stdout)
        r = self.run_tests("run", "--id", "fake:t1", FAKE_TIMEOUT="t1")  # the timeout is no proof: not cached
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("already passed on this code", r.stdout)
        self.assertIn("timeout: fake:t1 (marked red but timed out", r.stdout)

    def test_a_marked_test_the_budget_never_started_gets_no_test_timeout_advice(self):
        """A budget-killed timeout is not test_timeout: the marked test that never started says so, not to fail faster."""
        self.commit("more.fake", "t1\nt2 exclusive\n")
        self.mark("fake:t2")
        r = self.run_tests("run", "--id", "fake:t1", "--id", "fake:t2", "--budget", "2", FAKE_SLEEP="t1=60")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("over budget: the run spent its 2s of budget and was killed", r.stdout)
        self.assertIn("timeout: fake:t2 (the run's budget ran out before it started; marked red)", r.stdout)
        self.assertNotIn("make it fail within test_timeout", r.stdout)

    def test_no_marked_leaves_out_marked_tests_and_a_direct_id_still_runs_them(self):
        self.mark("fake:t1")
        r = self.run_tests("run", "--no-marked")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(" ".join(self.ran()).split()), ["b1", "t2"])
        r = self.run_tests("run", "--no-marked", "--id", "fake:t1", "--force")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(" ".join(self.ran()).split()), ["b1", "t2"])  # even a named marked id is left out
        r = self.run_tests("run", "--id", "fake:t1", "--force", FAKE_FAIL="t1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("red as marked: fake:t1", r.stdout)
        self.assertEqual(self.ran()[-1], "t1")  # a direct --id without --no-marked still runs it

    def test_a_cleared_mark_makes_it_a_plain_test_again(self):
        self.mark("fake:t1", "fake:t2")
        self.assertEqual([r["id"] for r in json.loads(self.run_tests("red", "--json").stdout)],
                         ["fake:t1", "fake:t2"])
        self.assertIn("marked red: 1 test(s) cleared", self.run_tests("red", "clear", "fake:t1").stdout)
        r = self.run_tests("run", FAKE_FAIL="t1,t2")
        self.assertEqual(r.returncode, 1)
        self.assertIn("failed: fake:t1\n", r.stdout)
        self.assertIn("red as marked: fake:t2", r.stdout)

    def test_the_filler_never_picks_a_marked_test_and_unknown_ids_are_refused(self):
        r = self.run_tests("red", "add", "fake:zz", "--why", "x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no such tests: fake:zz", r.stderr)
        self.assertIn("--why", self.run_tests("red", "add", "fake:t1").stderr)
        speed = types.SimpleNamespace(name="fast")
        pool = [types.SimpleNamespace(id=i, speed=speed, problems=lambda: []) for i in ("fake:t1", "fake:t2")]
        engine = module("tests.engine")
        self.assertEqual([t.id for t in engine.filler_pool(pool, [], {"fake:t1"})], ["fake:t2"])


class RedMarkTaskRoundTests(TestsProject, TestCase):
    """Under `--task`, a marked test runs only in its owner task's round: its owner catalog file's task, or a new
    unrecorded test of this branch; other tasks' rounds leave it out and say how many."""
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        r = self.run_tests("owners", "base")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        git(self.repo, "add", "_echo/data/tests/owners")
        git(self.repo, "commit", "-q", "-m", "owners base")
        git(self.repo, "push", "-q", "origin", "main")

    def mark(self, *ids: str) -> None:
        r = self.run_tests("red", "add", *ids, "--why", "the code comes in a later task")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        git(self.repo, "add", "_echo/data/tests/marks")
        git(self.repo, "commit", "-q", "-m", "marks")

    def record(self, task: str, *names: tuple[str, str]) -> None:
        for name, text in names:
            self.commit(name, text)
        r = self.run_tests("owners", "record", "--task", task, "--chain", "chain/c", "--base", "chain/c")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def task_one_chain(self) -> None:
        """main with its catalog; chain/c; task/1 with x1 marked red and recorded to task 1, merged into chain/c."""
        git(self.repo, "switch", "-q", "-c", "chain/c", "main")
        git(self.repo, "switch", "-q", "-c", "task/1")
        self.record("1", ("one.fake", "x1\n"))
        self.mark("fake:x1")

    def test_another_task_s_round_leaves_out_a_marked_test_and_says_how_many(self):
        self.task_one_chain()
        r = self.run_tests("run", "--task", "--base", "chain/c", FAKE_FAIL="x1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran(), ["x1"])
        self.assertIn("red as marked: fake:x1", r.stdout)

        git(self.repo, "switch", "-q", "chain/c")
        git(self.repo, "merge", "-q", "task/1")
        git(self.repo, "switch", "-q", "-c", "task/2")
        self.commit("two.fake", "y1\n")
        self.mark("fake:y1")  # new and unrecorded on this branch: its round's own

        before = len(self.ran())
        r = self.run_tests("run", "--task", "--base", "chain/c", FAKE_FAIL="x1,y1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran()[before:], ["y1"])  # task 1's marked x1 never ran
        self.assertIn("1 marked test(s) left out", r.stdout)
        self.assertIn("red as marked: fake:y1", r.stdout)
        self.assertNotIn("fake:x1", r.stdout)

        listed = self.run_tests("list", "--task", "--base", "chain/c", "--json")
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        self.assertEqual([t["id"] for t in json.loads(listed.stdout)], ["fake:y1"])
        self.assertIn("1 marked test(s) left out", listed.stderr)

        groups = self.run_tests("groups", "--task", "--base", "chain/c")
        self.assertEqual(groups.returncode, 0, groups.stdout + groups.stderr)
        self.assertEqual(groups.stdout.strip(), "")  # the notice is not group timing data for the flow to keep
        self.assertIn("1 marked test(s) left out", groups.stderr)

        r = self.run_tests("owners", "record", "--task", "2", "--chain", "chain/c", "--base", "chain/c")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        before = len(self.ran())
        r = self.run_tests("run", "--task", "--base", "chain/c", "--force", FAKE_FAIL="x1,y1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # recorded to task 2: still its round's
        self.assertEqual(self.ran()[before:], ["y1"])
        self.assertIn("1 marked test(s) left out", r.stdout)

        self.run_tests("red", "clear", "fake:x1", "fake:y1")  # the chain end's marks off: both plain tests now
        git(self.repo, "add", "_echo/data/tests/marks")
        git(self.repo, "commit", "-q", "-m", "marks off")
        before = len(self.ran())
        r = self.run_tests("run", "--task", "--base", "chain/c", FAKE_FAIL="x1,y1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(sorted(" ".join(self.ran()[before:]).split()), ["x1", "y1"])
        self.assertNotIn("left out", r.stdout)
        self.assertIn("failed: fake:x1", r.stdout)
        self.assertIn("failed: fake:y1", r.stdout)

    def test_a_marked_test_that_times_out_fails_its_owner_task_s_round(self):
        self.task_one_chain()
        r = self.run_tests("run", "--task", "--base", "chain/c", FAKE_TIMEOUT="x1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("timeout: fake:x1 (marked red but timed out: it proves nothing; make it fail within "
                      "test_timeout)", r.stdout)
        self.assertIn("1 failed or not run", r.stdout)

    def test_a_chain_branch_has_no_task_owned_marks(self):
        """During sync, --task on chain/c leaves every merged task's mark out (even one now passing would fail the
        chain's run); only the chain end, with the marks off, runs them all."""
        self.task_one_chain()
        git(self.repo, "switch", "-q", "chain/c")
        git(self.repo, "merge", "-q", "task/1")
        before = len(self.ran())
        r = self.run_tests("run", "--task", "--base", "main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran()[before:], [])
        self.assertIn("1 marked test(s) left out", r.stdout)

    def test_sync_leaves_out_a_marked_new_test_whose_owner_record_failed(self):
        """An uncatalogued marked test from a merged task is 'new' to the chain branch: it must not run in sync."""
        git(self.repo, "switch", "-q", "-c", "chain/c", "main")
        git(self.repo, "switch", "-q", "-c", "task/1")
        self.commit("one.fake", "x1\n")
        self.mark("fake:x1")  # no owner record: the record failed, the work handed in anyway
        git(self.repo, "switch", "-q", "chain/c")
        git(self.repo, "merge", "-q", "task/1")
        before = len(self.ran())
        r = self.run_tests("run", "--task", "--base", "main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran()[before:], [])
        self.assertIn("1 marked test(s) left out", r.stdout)

    def test_a_second_task_same_file_does_not_inherit_a_mark_its_owner_record_failed_to_catalogue(self):
        """The actual flow arguments (--task --base CHAIN): inherited uncatalogued marks stay out even when task 2
        edits the same test file; the omission count says one."""
        git(self.repo, "switch", "-q", "-c", "chain/c", "main")
        git(self.repo, "switch", "-q", "-c", "task/1")
        self.commit("shared.fake", "x1\n")
        self.mark("fake:x1")  # no owner record: uncatalogued
        git(self.repo, "switch", "-q", "chain/c")
        git(self.repo, "merge", "-q", "task/1")
        git(self.repo, "switch", "-q", "-c", "task/2")
        self.commit("shared.fake", "x1\ny1\n")  # task 2 edits the same test file
        before = len(self.ran())
        r = self.run_tests("run", "--task", "--base", "chain/c")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran()[before:], ["y1"])  # only task 2's own y1; task 1's marked x1 stays out
        self.assertIn("1 marked test(s) left out", r.stdout)

    def test_sync_on_a_task_branch_against_dev_still_leaves_an_inherited_mark_out(self):
        """flow's sync check passes --task --base DEV on an in-progress task branch; an inherited uncatalogued mark
        is still known by its chain fork."""
        git(self.repo, "switch", "-q", "-c", "chain/c", "main")
        git(self.repo, "switch", "-q", "-c", "task/1")
        self.commit("one.fake", "x1\n")
        self.mark("fake:x1")
        git(self.repo, "switch", "-q", "chain/c")
        git(self.repo, "merge", "-q", "task/1")
        git(self.repo, "switch", "-q", "-c", "task/2")
        self.commit("code.txt", "production only\n")
        before = len(self.ran())
        r = self.run_tests("run", "--task", "--base", "main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran()[before:], [])
        self.assertIn("1 marked test(s) left out", r.stdout)
