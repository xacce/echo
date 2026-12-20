"""The tests-repair task: its reds (the given tests, else the perma red ones) run through ARC at the dev branch's head;
those that pass are flaky, the rest become a matt-flow chain, one work task per test file with its tests, released."""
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


HEAD = "d" * 40  # the dev branch's head
RED_AT = "e" * 40  # where a source saw the tests red


class TestsRepairTests(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.repair = load_repair()
        self.flow = f = self.repair.flow
        self.calls, self.plans, self.gits, self.echoed, self.order = [], [], [], [], []
        self.marks, self.files, self.works = [], {}, []  # `tests perma --json`, {id: file} of `tests list`
        self.perma_file = "{}"  # the perma red map at the dev branch's head
        self.perma_rc = 0
        self.dirty = " M perma"  # what `git status` says of the perma file after a clear
        self.req = None  # the ARC request `arc show` answers
        self.task = {"id": 12, "type": "tests-repair", "fields": {"slot": "slot12", "request": 5}, "sections": []}
        f.tasks = self.tasks
        f.echo = self.echo
        f.git = self.git
        f.chain_base = lambda cwd, branch: f"origin/{branch}"
        f.dev_branch = lambda: "develop"
        f.worktree_of = lambda branch: None
        f.root = lambda: Path("main")
        f.has_origin = lambda cwd: True
        f.tests_info = lambda: {"unit": "tests", "perma": "_echo/data/tests/perma/red.json"}
        f.ensure_chain = lambda chain: self.order.append(("ensure", chain))
        f.plan = self.plan

    def tasks(self, *a):
        self.calls.append(a)
        if a[0] == "show":
            return self.task
        if a[0] == "list":
            return self.works
        return None

    def echo(self, *a, **k):
        self.echoed.append(a)
        out = lambda text="", rc=0, err="": types.SimpleNamespace(returncode=rc, stdout=text, stderr=err)
        if a[:3] == ("tests", "perma", "--json"):
            return out(json.dumps(self.marks)) if not self.perma_rc else out("", self.perma_rc, "invalid choice: 'perma'")
        if a[:2] == ("tests", "list"):
            ids = [a[n + 1] for n, x in enumerate(a) if x == "--id"]
            self.assertEqual(k["env"], {"ECHO_TESTS_NOT": ""})  # the ids are the selection
            return out(json.dumps([{"id": i, "file": self.files[i]} for i in ids if i in self.files]))
        if a[:2] == ("arc", "request"):
            self.req = {"id": 5, "state": "queued", "commit": a[3], "tests": [a[n + 1] for n, x in enumerate(a)
                                                                               if x == "--id"], "results": {},
                        "error": None, "waits": None}
            return out(json.dumps(self.req))
        if a[:2] == ("arc", "show"):
            return out(json.dumps(self.req)) if self.req else out("", 1, "no such request")
        return out()

    def git(self, *a, **k):
        self.gits.append(a)
        return {"rev-parse": HEAD, "show": self.perma_file, "status": self.dirty}.get(a[0], "")

    def plan(self, path: Path) -> dict:
        self.order.append(("plan",))
        self.plans.append(json.loads(path.read_text(encoding="utf-8")))
        return {"chain": "chain/repair-12", "land": 40}

    def arc(self, **results):
        """The request of the task: done, at the dev branch's head, with these results."""
        self.req = {"id": 5, "state": "done", "commit": HEAD, "tests": list(results), "results": results,
                    "error": None, "waits": None}

    def mark(self, *ids):
        self.marks = [{"id": i, "file": "x", "since": "abc1234567890", "why": "failed in a filler"} for i in ids]

    # --- the session: what the request says of each red ---

    def test_a_red_goes_into_the_chain_one_work_task_per_file_and_the_chain_is_released(self):
        self.arc(**{"py:a.T.x": "failed", "py:b.T.y": "too-slow", "py:a.T.z": "timeout"})
        self.files = {"py:a.T.x": "tests/a.py", "py:b.T.y": "tests/b.py", "py:a.T.z": "tests/a.py"}
        self.mark("py:a.T.x", "py:a.T.z")
        self.repair.run(12)
        (plan,) = self.plans
        self.assertEqual((plan["name"], plan["unit"]), ("repair-12", self.repair.UNIT))
        self.assertEqual([(t["title"], t["model_tag"], t["tests"]) for t in plan["tasks"]],
                         [("Fix the red tests of tests/a.py", "medium", ["py:a.T.x", "py:a.T.z"]),
                          ("Fix the red tests of tests/b.py", "medium", ["py:b.T.y"])])
        self.assertIn(f"- py:a.T.x: failed at the dev branch's head {HEAD[:10]}; perma red since abc1234567: "
                      "failed in a filler", plan["tasks"][0]["body"])
        self.assertIn(f"- py:b.T.y: too-slow at the dev branch's head {HEAD[:10]}\n", plan["tasks"][1]["body"] + "\n")
        self.assertIn(("release", "40"), self.calls)
        self.assertIn(("merge", "-q", "--ff-only", "origin/develop"), self.gits)
        self.assertIn(("branch", "-D", "repair/12"), self.gits)
        self.assertIn(("section", "12", "result", "chain/repair-12: 2 work task(s) for 3 red test(s), released "
                                                  "(#40)."), self.calls)
        self.assertEqual(self.calls[-1], ("move", "12", "done"))

    def test_a_red_that_passes_is_flaky_recorded_and_left_out_of_the_chain(self):
        self.arc(**{"py:a.T.x": "failed", "py:b.T.y": "failed", "py:f1": "passed", "py:f2": "passed"})
        self.files = {"py:a.T.x": "tests/a.py", "py:b.T.y": "tests/b.py", "py:f1": "tests/f.py",
                      "py:f2": "tests/f.py"}
        self.task["fields"].update(tests=["py:a.T.x", "py:b.T.y", "py:f1", "py:f2"], commit=RED_AT)
        self.repair.run(12)
        self.assertEqual([t["tests"] for t in self.plans[0]["tasks"]], [["py:a.T.x"], ["py:b.T.y"]])
        self.assertIn(("tests", "flaky", "add", "py:f1", "py:f2", "--passed", HEAD, "--source",
                       "tests-repair #12: a given list", "--red", RED_AT), self.echoed)
        self.assertIn(f"they were red at {RED_AT[:10]}", self.plans[0]["tasks"][0]["body"])
        (result,) = [c[3] for c in self.calls if c[:3] == ("section", "12", "result")]
        self.assertIn(f"Flaky (passed at {HEAD[:10]}; recorded in the tests journal): py:f1, py:f2.", result)
        self.assertNotIn(("tests", "perma", "clear"), [e[:3] for e in self.echoed])  # none of them was perma red

    def test_a_flaky_perma_red_test_leaves_perma_red_on_the_chains_branch_before_its_tasks_exist(self):
        self.arc(**{"py:a.T.x": "failed", "py:f1": "passed"})
        self.files = {"py:a.T.x": "tests/a.py"}
        self.mark("py:a.T.x", "py:f1")
        self.repair.run(12)
        self.assertIn(("tests", "flaky", "add", "py:f1", "--passed", HEAD, "--source", "tests-repair #12: perma red"),
                      self.echoed)
        self.assertIn(("tests", "perma", "clear", "py:f1"), self.echoed)
        perma = "_echo/data/tests/perma/red.json"
        self.assertIn(("add", "--", perma), self.gits)
        commit = next(g for g in self.gits if g[:2] == ("commit", "-q"))
        self.assertIn("#12 tests: 1 flaky test(s) off perma red", commit[3])
        self.assertIn(("push", "-q", "origin", "HEAD:refs/heads/chain/repair-12"), self.gits)
        self.assertIn(("merge", "-q", "--ff-only", "origin/chain/repair-12"), self.gits)
        self.assertEqual([o[0] for o in self.order], ["ensure", "plan"])  # the chain starts with the change in it
        (result,) = [c[3] for c in self.calls if c[:3] == ("section", "12", "result")]
        self.assertIn("Off perma red with the chain's merge: py:f1.", result)

    def test_all_passed_no_chain_and_the_task_is_done_naming_the_flaky_ones(self):
        self.arc(**{"py:f1": "passed", "py:f2": "passed"})
        self.mark("py:f1")
        self.repair.run(12)
        self.assertEqual(self.plans, [])
        self.assertNotIn("release", [c[0] for c in self.calls])
        self.assertIn(("tests", "flaky", "add", "py:f1", "py:f2", "--passed", HEAD, "--source",
                       "tests-repair #12: perma red"), self.echoed)
        (result,) = [c[3] for c in self.calls if c[:3] == ("section", "12", "result")]
        self.assertIn(f"No red test left at the dev branch's head {HEAD[:10]}: no chain.", result)
        self.assertIn("recorded in the tests journal): py:f1, py:f2.", result)
        # no chain carries the change into the dev branch: the mark stays, and the result says so
        self.assertIn("Still perma red", result)
        self.assertNotIn(("tests", "perma", "clear", "py:f1"), self.echoed)
        self.assertEqual(self.calls[-1], ("move", "12", "done"))

    def test_a_missing_test_and_one_no_longer_listed_leave(self):
        self.arc(**{"py:a.T.x": "failed", "py:gone": "missing", "py:moved": "failed"})
        self.files = {"py:a.T.x": "tests/a.py"}  # py:moved is no longer listed at the head the session starts from
        self.repair.run(12)
        self.assertEqual([t["tests"] for t in self.plans[0]["tasks"]], [["py:a.T.x"]])
        self.assertFalse([e for e in self.echoed if e[:2] == ("tests", "flaky")])  # no flaky record
        (result,) = [c[3] for c in self.calls if c[:3] == ("section", "12", "result")]
        self.assertIn("Gone at the dev branch's head (left out): py:gone, py:moved.", result)

    def test_a_test_a_work_task_still_going_got_since_the_request_is_left_out(self):
        self.arc(**{"py:a.T.x": "failed", "py:busy": "failed", "py:old": "failed"})
        self.files = {"py:a.T.x": "tests/a.py", "py:busy": "tests/c.py", "py:old": "tests/a.py"}
        self.works = [{"status": "work", "fields": {"repair_tests": ["py:busy"]}},
                      {"status": "done", "fields": {"repair_tests": ["py:old"]}}]  # done: given back
        self.repair.run(12)
        self.assertEqual([t["tests"] for t in self.plans[0]["tasks"]], [["py:a.T.x", "py:old"]])

    def test_the_work_model_tag_is_the_task_s_field(self):
        self.arc(**{"py:a.T.x": "failed"})
        self.files = {"py:a.T.x": "tests/a.py"}
        self.task["fields"].update(work_model_tag="high", work_agent_tags=["private"])
        self.repair.run(12)
        self.assertEqual(self.plans[0]["tasks"][0]["model_tag"], "high")
        self.assertEqual(self.plans[0]["tasks"][0]["agent_tags"], ["private"])

    def test_nothing_was_requested_nothing_to_take_and_done(self):
        del self.task["fields"]["request"]  # prepare found no red to run
        self.repair.run(12)
        self.assertEqual(self.plans, [])
        self.assertNotIn("release", [c[0] for c in self.calls])
        self.assertIn(("section", "12", "result", "No red test to take: none, or each one is given to a work task "
                                                  "already."), self.calls)
        self.assertEqual(self.calls[-1], ("move", "12", "done"))

    def test_a_failing_perma_list_blocks_the_task(self):
        self.arc(**{"py:a.T.x": "failed"})
        self.perma_rc = 2
        self.flow.run_as_agent(12, {self.repair.TYPE: self.repair.run})
        self.assertEqual(self.calls[-1][:3], ("move", "12", "blocked"))
        self.assertIn("`tests perma --json` failed: invalid choice", self.calls[-1][4])

    # --- prepare: the reds through ARC, then the slot ---

    def prepare(self):
        return self.repair.prepare({"task": self.task})

    def test_prepare_asks_arc_to_run_the_perma_red_tests_at_the_dev_head_and_waits(self):
        del self.task["fields"]["request"]
        self.perma_file = json.dumps({"py:a": {}, "py:busy": {}, "py:b": {}})
        self.works = [{"status": "work", "fields": {"repair_tests": ["py:busy"]}}]
        self.assertEqual(self.prepare(), {"wait": "ARC request 5 queued"})
        self.assertIn(("show", "origin/develop:_echo/data/tests/perma/red.json"), self.gits)
        self.assertIn(("arc", "request", "--commit", HEAD, "--id", "py:a", "--id", "py:b", "--json"), self.echoed)
        self.assertIn(("field", "12", "request", "5"), self.calls)
        self.assertNotIn("slot", [c[1] for c in self.calls if c[0] == "field"])  # no slot is held while it waits

    def test_prepare_takes_the_given_tests_as_the_reds(self):
        del self.task["fields"]["request"]
        self.perma_file = json.dumps({"py:perma": {}})  # the field tests are the reds: perma red is not read
        self.task["fields"]["tests"] = ["py:x", "py:y", "py:x"]
        self.prepare()
        self.assertIn(("arc", "request", "--commit", HEAD, "--id", "py:x", "--id", "py:y", "--json"), self.echoed)
        self.assertNotIn("show", [g[0] for g in self.gits])  # the perma red file is not read

    def test_a_given_red_a_work_task_still_going_got_is_not_requested(self):
        del self.task["fields"]["request"]
        self.works = [{"status": "work", "fields": {"repair_tests": ["py:x"]}}]
        self.task["fields"]["tests"] = ["py:x", "py:y"]
        self.prepare()
        self.assertIn(("arc", "request", "--commit", HEAD, "--id", "py:y", "--json"), self.echoed)

    def test_prepare_refuses_a_field_tests_that_is_no_list_of_ids(self):
        del self.task["fields"]["request"]
        self.task["fields"]["tests"] = "py:x"
        with self.assertRaisesRegex(self.flow.FlowError, "list of test ids"):
            self.prepare()

    def test_prepare_waits_while_the_request_is_not_done_and_says_why(self):
        self.req = {"id": 5, "state": "queued", "commit": HEAD, "tests": ["py:a"], "results": {}, "error": None,
                    "waits": "no slot tagged ARC"}
        self.assertEqual(self.prepare(), {"wait": "ARC request 5 queued: no slot tagged ARC"})
        self.assertNotIn("request", [a[1] for a in self.echoed if a[0] == "arc"])  # the same request, not a new one

    def test_a_request_error_blocks_and_opened_again_the_task_asks_anew(self):
        self.task["fields"]["tests"] = ["py:a"]  # given reds: opened again it has something to ask
        self.req = {"id": 5, "state": "done", "commit": HEAD, "tests": ["py:a"], "results": {}, "waits": None,
                    "error": "the run was lost 3 times"}
        self.assertEqual(self.prepare(), {"block": f"ARC request 5 at {HEAD[:10]}: the run was lost 3 times"})
        self.assertIn(("field", "12", "request", "--remove"), self.calls)
        del self.task["fields"]["request"]  # the field the block removed; the task is opened again
        self.assertEqual(self.prepare(), {"wait": "ARC request 5 queued"})
        self.assertIn(("arc", "request", "--commit", HEAD, "--id", "py:a", "--json"), self.echoed)
        self.assertIn(("field", "12", "request", "5"), self.calls)

    def test_no_red_to_run_goes_on_without_a_request(self):
        del self.task["fields"]["request"]
        self.task["fields"]["tests"] = []
        self.flow.slot_for = lambda *a: Path("slot12")
        self.assertEqual(self.prepare(), {"cwd": "slot12", "input": "tests-repair"})
        self.assertEqual([a for a in self.echoed if a[0] == "arc"], [])

    def test_a_perma_red_map_that_is_no_map_is_reported(self):
        del self.task["fields"]["request"]
        self.perma_file = "[1]"
        with self.assertRaisesRegex(self.flow.FlowError, "no perma red map"):
            self.prepare()

    def test_obsolete_work_tier_is_reported_before_anything_is_asked(self):
        self.task["fields"]["work_tier"] = "senior"
        with self.assertRaisesRegex(self.flow.FlowError, "work_model_tag"):
            self.prepare()
        self.assertEqual((self.calls, self.echoed), ([], []))

    def test_prepare_takes_its_own_branch_at_dev_and_a_script_session_once_the_request_is_done(self):
        self.arc(**{"py:a": "failed"})
        self.flow.slot_for = lambda name, branch, base: Path("slot12") if (name, branch, base) == \
            ("repair12", "repair/12", "develop") else None
        out = self.prepare()
        self.assertEqual(out, {"cwd": "slot12",
                               "input": "tests-repair"})  # the agent: the unit's own command
        self.assertIn(("field", "12", "slot", json.dumps("slot12")), self.calls)

    def test_prepare_waits_when_every_slot_is_taken(self):
        self.arc(**{"py:a": "failed"})
        self.flow.slot_for = lambda *a: "all slots are taken"
        self.assertEqual(self.prepare(), {"wait": "all slots are taken"})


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
