"""The tests-repair task: the perma red tests no chain works on become a matt-flow chain, one work task per test file
with its tests, released."""
import importlib.util
import json
import os
import sys
import types
import unittest
from pathlib import Path

from echo import testkit
from echo.testkit import TestCase, module

_SHARED = {}


def shared_api():
    """tests-repair's api on one project the module's tests share."""
    if "api" not in _SHARED:
        p = testkit.Project(["tests-repair"], local={"requires": {"tests-repair": ">=1"}})
        unittest.addModuleCleanup(p.close)
        _SHARED["project"], _SHARED["api"] = p, p.api("tests-repair")
    return _SHARED["api"]


def fresh(dotted: str):
    """A fresh copy of a built module (its globals are the test's to stub)."""
    built = module(dotted)
    spec = importlib.util.spec_from_file_location(built.__name__, built.__file__)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def load_repair():
    """repair.py over a fresh matt-flow flow (the module it uses), bound as tests-repair binds it."""
    repair = fresh("tests-repair.repair")
    repair.flow = fresh("matt-flow.flow")
    repair.bind(shared_api())
    return repair


class TestsRepairTests(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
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
        f.root = lambda: Path("main")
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

    def test_flow_acts_as_matt_flow(self):
        self.assertEqual(self.flow.API.unit.name, "matt-flow")

    def test_one_work_task_per_file_with_its_tests_and_the_chain_is_released(self):
        self.rows(("py:a.T.x", "tests/a.py"), ("py:b.T.y", "tests/b.py"), ("py:a.T.z", "tests/a.py"),
                  ("py:gone", None), ("py:busy", "tests/c.py"))
        self.works = [{"status": "work", "fields": {"repair_tests": ["py:busy"]}},
                      {"status": "done", "fields": {"repair_tests": ["py:a.T.x"]}}]  # done: given back
        self.repair.run(12)
        (plan,) = self.plans
        self.assertEqual((plan["name"], plan["unit"]), ("repair-12", self.repair.UNIT))
        self.assertEqual([(t["title"], t["model_tag"], t["tests"]) for t in plan["tasks"]],
                         [("Fix the perma red tests of tests/a.py", "medium", ["py:a.T.x", "py:a.T.z"]),
                          ("Fix the perma red tests of tests/b.py", "medium", ["py:b.T.y"])])
        self.assertIn("- py:a.T.x (perma red since abc1234567): failed in a filler", plan["tasks"][0]["body"])
        self.assertIn(("release", "40"), self.calls)
        self.assertIn(("merge", "-q", "--ff-only", "origin/develop"), self.gits)
        self.assertIn(("branch", "-D", "repair/12"), self.gits)
        self.assertIn(("section", "12", "result", "chain/repair-12: 2 work task(s) for 3 perma red test(s), "
                                                  "released (#40)."), self.calls)
        self.assertEqual(self.calls[-1], ("move", "12", "done"))

    def test_the_work_model_tag_is_the_task_s_field(self):
        self.rows(("py:a.T.x", "tests/a.py"))
        self.task["fields"].update(work_model_tag="high", work_agent_tags=["private"])
        self.repair.run(12)
        self.assertEqual(self.plans[0]["tasks"][0]["model_tag"], "high")
        self.assertEqual(self.plans[0]["tasks"][0]["agent_tags"], ["private"])

    def test_obsolete_work_tier_is_reported_before_booking_a_slot(self):
        self.task["fields"]["work_tier"] = "senior"
        with self.assertRaisesRegex(self.flow.FlowError, "work_model_tag"):
            self.repair.prepare({"task": self.task})
        self.assertEqual(self.calls, [])

    def test_nothing_to_take_no_chain_and_done(self):
        self.repair.run(12)
        self.assertEqual(self.plans, [])
        self.assertNotIn("release", [c[0] for c in self.calls])
        self.assertEqual(self.calls[-1], ("move", "12", "done"))

    def test_a_failing_perma_list_blocks_the_task(self):
        self.perma.returncode, self.perma.stdout, self.perma.stderr = 2, "", "invalid choice: 'perma'"
        self.flow.run_as_agent(12, {self.repair.TYPE: self.repair.run})
        self.assertEqual(self.calls[-1][:3], ("move", "12", "blocked"))
        self.assertIn("`tests perma --json` failed: invalid choice", self.calls[-1][4])

    def test_prepare_takes_its_own_branch_at_dev_and_a_script_session(self):
        self.flow.slot_for = lambda name, branch, base: Path("slot12") if (name, branch, base) == \
            ("repair12", "repair/12", "develop") else None
        out = self.repair.prepare({"task": self.task})
        self.assertEqual(out, {"cwd": "slot12",
                               "input": "tests-repair"})  # the agent: the unit's own command
        self.assertIn(("field", "12", "slot", json.dumps("slot12")), self.calls)

    def test_prepare_waits_when_every_slot_is_taken(self):
        self.flow.slot_for = lambda *a: "all slots are taken"
        self.assertEqual(self.repair.prepare({"task": self.task}), {"wait": "all slots are taken"})


class StepTests(TestCase):
    """The commands the runner calls, on a real project."""

    def setUp(self):
        super().setUp()
        self.p = self.project(units=["tests-repair"], local={"requires": {"tests-repair": ">=1"}})

    def step(self, phase: str):
        task = {"id": 3, "type": "tests-repair", "fields": {}, "sections": []}
        return self.p.run("tests-repair", "step", phase, input=json.dumps({"task": task, "deps": [], "message": ""}))

    def test_the_type_is_contributed(self):
        r = self.p.run("explain", "tasks:types")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("tests-repair", r.stdout)

    def test_a_prepare_that_cannot_go_on_answers_block(self):
        r = self.step("prepare")  # no dev branch: pr refuses to start the slot
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("block", json.loads(r.stdout))

    def test_finish_does_nothing(self):
        r = self.step("finish")
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)


if __name__ == "__main__":
    unittest.main()
