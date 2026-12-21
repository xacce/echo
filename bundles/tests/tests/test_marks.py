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
