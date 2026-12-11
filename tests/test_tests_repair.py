"""The tests-repair task (bundle tests-repair): the perma red tests no chain works on become a matt-flow chain, one
work task per test file with its tests, released."""
import importlib.util
import json
import os
import sys
import types
import unittest
from pathlib import Path

from tests.test_mattflow import SOURCE, load_flow


def load_repair():
    """testsrepair.py from the bundle's sources, over a fresh mattflow (the module it imports as `flow`)."""
    flow = load_flow()
    saved = sys.modules.get("mattflow")
    sys.modules["mattflow"] = flow
    try:
        spec = importlib.util.spec_from_file_location(
            "testsrepair_unit", SOURCE / "bundles/tests-repair/files/scripts/testsrepair.py")
        repair = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(repair)
    finally:
        if saved is None:
            del sys.modules["mattflow"]
        else:
            sys.modules["mattflow"] = saved
    return repair


class TestsRepairTests(unittest.TestCase):
    def setUp(self):
        self.repair = load_repair()
        self.flow = f = self.repair.flow
        self.calls, self.plans, self.gits = [], [], []
        self.perma = types.SimpleNamespace(returncode=0, stdout="[]", stderr="")
        self.works = []
        self.task = {"id": 12, "type": "tests-repair", "fields": {"slot": "slot12"}, "sections": []}
        f.tasks = self.tasks
        f.echo = lambda *a, **k: self.perma if a[:2] == ("tests", "perma") else types.SimpleNamespace(returncode=0)
        f.git = lambda *a, **k: self.gits.append(a) or ""
        f.chain_base = lambda cwd, branch: f"origin/{branch}"
        f.dev_branch = lambda: "develop"
        f.worktree_of = lambda branch: None
        f.plan = self.plan

    def tasks(self, *a):
        self.calls.append(a)
        if a[0] == "show":
            return self.task
        if a[0] == "list":
            return self.works
        return None

    def plan(self, path: Path) -> dict:
        self.plans.append(json.loads(path.read_text(encoding="utf-8")))
        return {"chain": "chain/repair-12", "land": 40}

    def rows(self, *rows):
        self.perma.stdout = json.dumps([{"id": i, "file": f, "since": "abc1234567890", "why": "failed in a filler"}
                                        for i, f in rows])

    def test_one_work_task_per_file_with_its_tests_and_the_chain_is_released(self):
        self.rows(("py:a.T.x", "tests/a.py"), ("py:b.T.y", "tests/b.py"), ("py:a.T.z", "tests/a.py"),
                  ("py:gone", None), ("py:busy", "tests/c.py"))
        self.works = [{"status": "work", "fields": {"repair_tests": ["py:busy"]}},
                      {"status": "done", "fields": {"repair_tests": ["py:a.T.x"]}}]  # done: given back
        self.repair.run(12)
        (plan,) = self.plans
        self.assertEqual((plan["name"], plan["unit"]), ("repair-12", self.repair.UNIT))
        self.assertEqual([(t["title"], t["tier"], t["tests"]) for t in plan["tasks"]],
                         [("Fix the perma red tests of tests/a.py", "middle", ["py:a.T.x", "py:a.T.z"]),
                          ("Fix the perma red tests of tests/b.py", "middle", ["py:b.T.y"])])
        self.assertIn("- py:a.T.x (perma red since abc1234567): failed in a filler", plan["tasks"][0]["body"])
        self.assertIn(("release", "40"), self.calls)
        self.assertIn(("merge", "-q", "--ff-only", "origin/develop"), self.gits)
        self.assertIn(("section", "12", "result", "chain/repair-12: 2 work task(s) for 3 perma red test(s), "
                                                  "released (#40)."), self.calls)
        self.assertEqual(self.calls[-1], ("move", "12", "done"))

    def test_the_work_tier_is_the_task_s_field(self):
        self.rows(("py:a.T.x", "tests/a.py"))
        self.task["fields"]["work_tier"] = "senior"
        self.repair.run(12)
        self.assertEqual(self.plans[0]["tasks"][0]["tier"], "senior")

    def test_nothing_to_take_no_chain_and_done(self):
        self.repair.run(12)
        self.assertEqual(self.plans, [])
        self.assertNotIn("release", [c[0] for c in self.calls])
        self.assertEqual(self.calls[-1], ("move", "12", "done"))

    def test_a_failing_perma_list_blocks_the_task(self):
        self.perma.returncode, self.perma.stderr = 2, "invalid choice: 'perma'"
        os.environ["ECHO_TASK_SCOPE"] = "12"
        self.addCleanup(os.environ.pop, "ECHO_TASK_SCOPE", None)
        sys_stdin, sys.stdin = sys.stdin, types.SimpleNamespace(read=lambda: "")
        self.addCleanup(setattr, sys, "stdin", sys_stdin)
        self.assertEqual(self.repair.run_as_agent(), 0)
        self.assertEqual(self.calls[-1][:3], ("move", "12", "blocked"))
        self.assertIn("tests bundle 21", self.calls[-1][4])


if __name__ == "__main__":
    unittest.main()
