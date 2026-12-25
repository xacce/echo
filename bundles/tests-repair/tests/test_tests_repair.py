"""The tests-repair task: its reds (the given tests, else the perma red ones) run through ARC at the dev branch's head
commit; those that pass are flaky, the rest become a matt-flow chain, one work task per test file with its tests,
released."""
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
NEW = "f" * 40  # a dev branch that moved ahead
RED_AT = "e" * 40  # where a source saw the tests red
PERMA = "_echo/data/tests/perma/red.json"
PERMA_STAMP = "_echo/data/tests/perma/.format"


class TestsRepairTests(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.repair = load_repair()
        self.flow = f = self.repair.flow
        self.calls, self.plans, self.gits, self.echoed, self.raw_echoed, self.order = [], [], [], [], [], []
        self.raw_calls = []  # task commands before files are expanded, to check argv stays small
        self.marks, self.files, self.works = [], {}, []  # `tests perma --json`, {id: file} of `tests list`
        self.perma_file = "{}"  # the perma red map at the dev branch's head
        self.perma_present = True
        self.perma_bad_ref = False
        self.perma_rc = 0
        self.head = HEAD  # the dev branch's head now
        self.work_head = HEAD  # the worktree's HEAD
        self.commits = 0
        self.remote = {}  # origin branches: branch -> sha
        self.dirty = " M perma"  # what `git status` says of the perma file after a clear
        self.req = None  # the ARC request `arc show` answers
        self.next_req = 5  # the next request number `arc request` makes
        self.taken = []  # the requests `arc take` took (ARC removed them)
        self.release_calls, self.fail_release = 0, 0
        self.fail_plan = False
        self.plan_attempts = 0
        self.fail_merge = 0
        self.merged = []
        self.real_merge_pr = self.repair.merge_pr
        self.repair.merge_pr = self.merge_pr
        self.perma_verify_rc = 0
        self.gh_views, self.gh_merges = [], []
        self.slot_release_rc = 0
        self.notified = []
        self.merge_commit = "b" * 40
        self.task = {"id": 12, "type": "tests-repair", "fields": {"slot": "slot12", "request": 5}, "sections": []}
        f.tasks = self.tasks
        f.echo = self.echo
        f.git = self.git
        f.chain_base = lambda cwd, b: f"origin/{b}"
        f.dev_branch = lambda: "develop"
        f.worktree_of = lambda b: None
        f.root = lambda: Path("main")
        f.has_origin = lambda cwd: True
        f.tests_info = lambda: {"unit": "tests", "perma": PERMA}
        f.has_tests = lambda: False
        f.merged_dev = lambda name, commit: self.notified.append((name, commit)) or {}
        f.ensure_chain = lambda chain: self.order.append(("ensure", chain))
        f.plan = self.plan

    def tasks(self, *a):
        self.raw_calls.append(a)
        if a[0] == "show":
            self.calls.append(a)
            return self.task
        if a[0] == "list":
            self.calls.append(a)
            found = list(self.works)
            if "--label" in a:
                label = a[a.index("--label") + 1]
                found = [t for t in found if label in (t.get("labels") or [])]
            if "--type" in a:
                typ = a[a.index("--type") + 1]
                found = [t for t in found if t.get("type", "work") == typ]
            return found
        if "--from-file" in a:
            path = Path(a[a.index("--from-file") + 1])
            text = path.read_text(encoding="utf-8")  # the file is gone after the call
            if a[0] == "field":
                a = ("field", a[1], a[2], text)
            elif a[0] == "section":
                a = ("section", a[1], a[2], text)
        self.calls.append(a)
        if a[0] == "field":
            key = a[2]
            if "--remove" in a:
                self.task["fields"].pop(key, None)
            else:
                try:
                    value = json.loads(a[3])
                except ValueError:
                    value = a[3]
                self.task["fields"][key] = value
        if a[0] == "move" and len(a) > 2:
            for t in self.works:
                if str(t.get("id")) == str(a[1]):
                    t["status"] = a[2]
        if a[0] == "release":
            self.release_calls += 1
            if self.fail_release:
                self.fail_release -= 1
                raise self.flow.FlowError("release failed")
        return None

    def expand(self, a):
        """The command with a --ids-file path read now and its ids put where the flags put them (the file is gone
        when the test checks)."""
        a = list(a)
        if "--ids-file" in a:
            i = a.index("--ids-file")
            ids = [x.strip() for x in Path(a[i + 1]).read_text(encoding="utf-8").splitlines() if x.strip()]
            positional = tuple(a[:3]) in (("tests", "flaky", "add"), ("tests", "perma", "clear"))
            repl = ids if positional else [x for tid in ids for x in ("--id", tid)]
            a = a[:i] + repl + a[i + 2:]
        return tuple(a)

    def echo(self, *a, **k):
        self.raw_echoed.append(a)
        a = self.expand(a)
        self.echoed.append(a)
        out = lambda text="", rc=0, err="": types.SimpleNamespace(returncode=rc, stdout=text, stderr=err)
        if a[:3] == ("tests", "perma", "--json"):
            return out(json.dumps(self.marks)) if not self.perma_rc else out("", self.perma_rc, "invalid choice: 'perma'")
        if a[:2] == ("tests", "list"):
            ids = [a[n + 1] for n, x in enumerate(a) if x == "--id"]
            unknown = [i for i in ids if i not in self.files]
            if unknown and "--allow-missing" not in a:
                return out("", 1, f"no such tests: {', '.join(unknown)}")
            self.assertEqual(k["env"], {"ECHO_TESTS_NOT": ""})  # the ids are the selection
            return out(json.dumps([{"id": i, "file": self.files[i]} for i in ids if i in self.files]))
        if a[:2] == ("arc", "request"):
            commit = a[a.index("--commit") + 1]
            n = max(self.next_req, (self.req.get("id", 0) + 1) if self.req else 0)
            self.req = {"id": n, "state": "queued", "commit": commit,
                        "tests": [a[i + 1] for i, x in enumerate(a) if x == "--id"], "results": {},
                        "error": None, "waits": None, "explicit": "--explicit" in a, "tests_api": 3}
            self.next_req = n + 1
            return out(json.dumps(self.req))
        if a[:2] == ("arc", "show"):
            return out(json.dumps(self.req)) if self.req else out("", 1, "no such request")
        if a[:2] == ("arc", "take"):  # the answer, then the request is gone; its number is never given again
            if not self.req or str(self.req["id"]) != a[2]:
                return out("", 1, "arc: no such request")
            if self.req["state"] != "done":
                return out("", 1, f"arc: request {a[2]} is not finished ({self.req['state']}): take it once it is done")
            req, self.req = self.req, None
            self.taken.append(req["id"])
            self.next_req = max(self.next_req, req["id"] + 1)
            return out(json.dumps(req))
        if a[:3] == ("tests", "perma", "clear"):
            self.marks = [r for r in self.marks if r["id"] not in a[3:]]
            return out("perma red: cleared")
        if a[:2] == ("pr", "open"):
            return out("https://example.test/pr/1\n")
        if a[:2] == ("pr", "verify"):
            return out("PR 1: opened by pr open\n") if not self.perma_verify_rc else out("", 1, "not opened by pr open")
        if a[:2] == ("slots", "release"):
            return out("released slot 2\n") if not self.slot_release_rc else out("", self.slot_release_rc, "slot is another task's")
        return out()

    def git(self, *a, **k):
        self.gits.append(a)
        if a[0] == "rev-parse":
            if "HEAD" in a:
                return self.work_head
            if a[-1].startswith("refs/heads/"):
                return self.remote.get(a[-1].removeprefix("refs/heads/"), "")
            return self.head
        if a[0] == "show":
            return self.perma_file
        if a[0] == "ls-tree":
            if self.perma_bad_ref:
                raise self.flow.FlowError("git ls-tree: bad ref")
            return f"100644 blob x\t{a[-1]}" if self.perma_present else ""
        if a[0] == "ls-remote":
            chain = a[-1]
            sha = self.remote.get(chain, "")
            return f"{sha}\trefs/heads/{chain}" if sha else ""
        if a[0] == "push":
            spec = a[-1] if len(a) > 3 else ""
            if ":" in spec:
                left, right = spec.split(":", 1)
                chain = right.removeprefix("refs/heads/")
                self.remote[chain] = self.work_head if left == "HEAD" else left
            return ""
        if a[0] == "status":
            return self.dirty
        if a[0] == "commit":
            self.dirty = ""  # the store paths are committed now: a retry finds nothing to commit
            self.commits += 1
            self.work_head = f"{self.commits:040x}"
            return ""
        return ""

    def plan(self, path: Path) -> dict:
        self.order.append(("plan",))
        self.plan_attempts += 1
        plan = json.loads(path.read_text(encoding="utf-8"))
        if self.fail_plan:
            if self.fail_plan == "partial":
                first = plan["tasks"][0]["tests"]
                self.works.append({"id": 77, "type": "work", "status": "draft", "labels": ["chain:repair-12"],
                                   "fields": {"repair_tests": first, "plan_token": plan.get("token"),
                                              "chain": "chain/repair-12"}})
            raise self.flow.FlowError("a task has no model_tag")
        self.plans.append(plan)
        return {"chain": "chain/repair-12", "land": 40}

    def merge_pr(self, cwd, url, branch_name, base, expected_head):
        self.merged.append((str(cwd), url, branch_name, base))
        if self.fail_merge:
            self.fail_merge -= 1
            raise self.flow.FlowError("gh pr merge failed")
        return self.merge_commit

    def arc(self, **results):
        """The request of the task: done, at the dev branch's head, with these results."""
        if "tests" not in self.task["fields"]:
            self.perma_file = json.dumps({k: {"since": "x", "why": "y"} for k in results})
        self.req = {"id": 5, "state": "done", "commit": HEAD, "tests": list(results), "results": results,
                    "error": None, "waits": None, "explicit": True, "tests_api": 3, "report_version": 1}
        self.selected()

    def selected(self):
        """The task's stored request (self.req) was selected from its source as it is now: the field
        request_selection prepare saved with it."""
        self.task["fields"]["request_selection"] = self.repair.selection(self.task, self.req)

    def mark(self, *ids):
        self.marks = [{"id": i, "file": "x", "since": "abc1234567890", "why": "failed in a filler"} for i in ids]

    def result(self) -> str:
        (result,) = [c[3] for c in self.calls if c[:3] == ("section", "12", "result")]
        return result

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
        self.assertFalse([g for g in self.gits if g[0] == "merge"])  # the worktree stays at its pinned commit
        self.assertIn(("branch", "-D", "repair/12"), self.gits)
        self.assertIn(("section", "12", "result", "chain/repair-12: 2 work task(s) for 3 red test(s), released "
                                                  "(#40)."), self.calls)
        self.assertEqual(self.calls[-1], ("move", "12", "done"))
        self.assertEqual((self.taken, self.req), ([5], None))  # done: its request taken from ARC, gone

    def test_a_request_arc_no_longer_has_is_asked_anew_unless_the_plan_is_published(self):
        self.arc(**{"py:a": "failed"})
        self.files = {"py:a": "tests/a.py"}
        self.req, self.next_req = None, 6  # ARC's backstop removed it (the task waited past a day); 5 never again
        self.repair.run(12)
        self.assertEqual(self.plans, [])
        self.assertIn(("field", "12", "request", "--remove"), self.calls)
        self.assertEqual(self.calls[-1], ("move", "12", "open"))  # prepared again: a new request at dev's head
        self.assertIn("ARC request 5 is gone", self.result())
        self.assertEqual(self.prepare(), {"wait": "ARC request 6 queued"})

    def test_a_published_plan_finishes_without_its_request(self):
        """Published, its release failed (blocked); ARC's backstop removed the request and dev moved on with another
        red meanwhile: opened again, prepare asks no new request and the session releases the published plan."""
        self.arc(**{"py:a": "failed"})
        self.files = {"py:a": "tests/a.py"}
        self.mark("py:a")
        self.fail_release = 1
        self.flow.run_as_agent(12, {self.repair.TYPE: self.repair.run})
        self.assertTrue(self.task["fields"]["repair_state"]["published"])
        self.req, self.next_req = None, 6  # removed by ARC's backstop while the task was blocked
        self.head = NEW
        self.perma_file = json.dumps({"py:a": {}, "py:b": {}})  # another red at the new head
        self.flow.slot_for = lambda *a: Path("slot12")
        self.assertEqual(self.prepare(), {"cwd": "slot12", "input": "tests-repair"})
        self.assertFalse([e for e in self.echoed if e[:2] == ("arc", "request")])  # never a new request
        self.repair.run(12)  # the published plan needs it no more: released, done
        self.assertEqual((len(self.plans), self.release_calls), (1, 2))
        self.assertEqual(self.calls[-1], ("move", "12", "done"))
        self.assertEqual(self.taken, [])

    def test_a_red_that_passes_is_flaky_recorded_and_left_out_of_the_chain(self):
        self.task["fields"].update(tests=["py:a.T.x", "py:b.T.y", "py:f1", "py:f2"], commit=RED_AT)
        self.arc(**{"py:a.T.x": "failed", "py:b.T.y": "failed", "py:f1": "passed", "py:f2": "passed"})
        self.files = {"py:a.T.x": "tests/a.py", "py:b.T.y": "tests/b.py", "py:f1": "tests/f.py",
                      "py:f2": "tests/f.py"}
        self.repair.run(12)
        self.assertEqual([t["tests"] for t in self.plans[0]["tasks"]], [["py:a.T.x"], ["py:b.T.y"]])
        self.assertIn(("tests", "flaky", "add", "py:f1", "py:f2", "--passed", HEAD, "--source",
                       "tests-repair #12: a given list", "--red", RED_AT), self.echoed)
        self.assertIn(f"they were red at {RED_AT[:10]}", self.plans[0]["tasks"][0]["body"])
        result = self.result()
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
        add = next(g for g in self.gits if g[:2] == ("add", "--"))
        commit = next(g for g in self.gits if g[:2] == ("commit", "-q"))
        self.assertEqual(add[2:], (PERMA_STAMP, PERMA))  # the store's paths and its format stamp, nothing else
        self.assertEqual(commit[4:], ("--", PERMA_STAMP, PERMA))
        self.assertIn("#12 tests: 1 flaky test(s) off perma red", commit[3])
        self.assertIn(("push", "-q", "origin", f"{HEAD}:refs/heads/chain/repair-12"), self.gits)  # made from the SHA
        self.assertIn(("push", "-q", "origin", "HEAD:refs/heads/chain/repair-12"), self.gits)
        self.assertEqual([o[0] for o in self.order], ["plan"])  # planned first, then the branch is made
        result = self.result()
        self.assertIn("Off perma red with the chain's merge: py:f1.", result)

    def test_all_passed_no_chain_off_perma_red_through_a_metadata_pr_and_named_flaky(self):
        self.arc(**{"py:f1": "passed", "py:f2": "passed"})
        self.mark("py:f1")
        self.repair.run(12)
        self.assertEqual(self.plans, [])
        self.assertNotIn("release", [c[0] for c in self.calls])
        self.assertIn(("tests", "flaky", "add", "py:f1", "py:f2", "--passed", HEAD, "--source",
                       "tests-repair #12: perma red"), self.echoed)
        self.assertIn(("tests", "perma", "clear", "py:f1"), self.echoed)
        self.assertEqual(self.marks, [])  # the next perma selection here finds no mark
        add = next(g for g in self.gits if g[:2] == ("add", "--"))
        self.assertEqual(add[2:], (PERMA_STAMP, PERMA))
        self.assertIn(("pr", "open", "--title", "#12 tests: flaky tests off perma red", "--body",
                       "Flaky tests passed at the dev branch's head dddddddddd; no repair work was needed, so this "
                       "only takes 1 test(s) off perma red."), self.echoed)
        self.assertEqual(self.merged, [("slot12", "https://example.test/pr/1", "repair/12", "develop")])
        result = self.result()
        self.assertIn(f"No red test left at the dev branch's head {HEAD[:10]}: no chain; off perma red via PR "
                      "https://example.test/pr/1.", result)
        self.assertIn("Flaky (passed at dddddddddd; recorded in the tests journal): py:f1, py:f2.", result)
        self.assertIn("Off perma red via PR https://example.test/pr/1: py:f1.", result)
        self.assertNotIn(("tests", "perma", "clear", "py:f2"), self.echoed)  # not marked: only the marked one
        self.assertEqual(self.calls[-1], ("move", "12", "done"))

    def test_passed_plus_missing_also_off_perma_red_with_no_chain(self):
        self.arc(**{"py:f1": "passed", "py:gone": "missing"})
        self.mark("py:f1")
        self.repair.run(12)
        self.assertEqual(self.plans, [])
        self.assertIn(("tests", "perma", "clear", "py:f1"), self.echoed)
        self.assertEqual(len(self.merged), 1)
        result = self.result()
        self.assertIn("Gone at the dev branch's head (left out): py:gone.", result)

    def test_a_skipped_red_is_not_flaky_not_cleared_and_not_planned(self):
        self.arc(**{"py:s": "skipped", "py:i": "incomplete", "py:u": "unknown"})
        self.mark("py:s", "py:i", "py:u")
        self.repair.run(12)
        self.assertEqual(self.plans, [])
        self.assertFalse([e for e in self.echoed if e[:3] == ("tests", "flaky", "add")])
        self.assertFalse([e for e in self.echoed if e[:3] == ("tests", "perma", "clear")])
        self.assertEqual([m["id"] for m in self.marks], ["py:s", "py:i", "py:u"])
        result = self.result()
        self.assertIn(f"No confirmed red test at the dev branch's head {HEAD[:10]}: no chain; some outcomes are not "
                      "confirmed.", result)
        self.assertIn("Not confirmed (left as they are): py:s (skipped), py:i (incomplete), py:u (unknown).", result)
        self.assertEqual(self.calls[-1], ("move", "12", "done"))

    def test_a_missing_test_and_one_no_longer_listed_leave(self):
        self.arc(**{"py:a.T.x": "failed", "py:gone": "missing", "py:moved": "failed"})
        self.files = {"py:a.T.x": "tests/a.py"}  # py:moved is no longer listed at the commit the session starts from
        self.repair.run(12)
        self.assertEqual([t["tests"] for t in self.plans[0]["tasks"]], [["py:a.T.x"]])
        self.assertFalse([e for e in self.echoed if e[:2] == ("tests", "flaky")])  # no flaky record
        listed = next(e for e in self.echoed if e[:2] == ("tests", "list"))
        self.assertIn("--allow-missing", listed)
        result = self.result()
        self.assertIn("Gone at the dev branch's head (left out): py:gone, py:moved.", result)

    def test_a_red_a_work_task_still_going_was_given_is_deferred_not_planned(self):
        self.arc(**{"py:a": "failed"})
        self.files = {"py:a": "tests/a.py"}
        self.works = [{"status": "work", "fields": {"repair_tests": ["py:a"]}}]
        self.repair.run(12)
        self.assertEqual(self.plans, [])
        result = self.result()
        self.assertIn("No new chain: the still red test(s) are already given to a work task: py:a.", result)
        self.assertIn("Already given to a work task (left out): py:a (failed).", result)
        self.assertNotIn("No red test left", result)  # distinguished from nothing to take

    def test_a_test_a_work_task_still_going_got_since_the_request_is_left_out(self):
        self.arc(**{"py:a.T.x": "failed", "py:busy": "failed", "py:old": "failed"})
        self.files = {"py:a.T.x": "tests/a.py", "py:busy": "tests/c.py", "py:old": "tests/a.py"}
        self.works = [{"status": "work", "fields": {"repair_tests": ["py:busy"]}},
                      {"status": "done", "fields": {"repair_tests": ["py:old"]}}]  # done: given back
        self.repair.run(12)
        self.assertEqual([t["tests"] for t in self.plans[0]["tasks"]], [["py:a.T.x", "py:old"]])

    def test_a_busy_red_that_passed_is_not_journaled_and_its_perma_mark_is_not_cleared(self):
        self.arc(**{"py:j": "failed", "py:busy": "passed"})
        self.files = {"py:j": "tests/j.py"}
        self.mark("py:busy")
        self.works = [{"status": "work", "fields": {"repair_tests": ["py:busy"]}}]
        self.repair.run(12)
        self.assertEqual([t["tests"] for t in self.plans[0]["tasks"]], [["py:j"]])
        self.assertFalse([e for e in self.echoed if e[:3] == ("tests", "flaky", "add")])
        self.assertEqual(self.marks[0]["id"], "py:busy")  # not cleared
        result = self.result()
        self.assertIn("Already given to a work task (left out): py:busy (passed).", result)
        self.assertNotIn("Flaky", result)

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

    # --- revision consistency and retry safety ---

    def test_dev_moving_while_the_request_waits_restarts_actualization_at_the_new_head(self):
        self.task["fields"].update(tests=["py:a"], request=5)
        self.req = {"id": 5, "state": "done", "commit": HEAD, "tests": ["py:a"], "results": {"py:a": "passed"},
                    "error": None, "waits": None, "explicit": True, "tests_api": 3, "report_version": 1}
        self.selected()
        self.head = NEW  # dev advanced while ARC ran
        self.assertEqual(self.repair.prepare({"task": self.task}), {"wait": "ARC request 6 queued"})
        self.assertIn(("field", "12", "request", "--remove"), self.calls)
        self.assertIn(("arc", "request", "--commit", NEW, "--id", "py:a",
                       "--explicit", "--budget", "auto", "--json"), self.echoed)
        self.assertEqual(self.task["fields"]["request"], 6)
        self.assertNotIn(("field", "12", "slot", self.task["fields"].get("slot")), self.calls)

    def test_a_dev_that_moved_before_the_session_restarts_actualization(self):
        self.arc(**{"py:a": "failed"})
        self.files = {"py:a": "tests/a.py"}
        self.head = NEW
        self.repair.run(12)
        self.assertIn(("field", "12", "request", "--remove"), self.calls)
        self.assertIn(("field", "12", "slot", "--remove"), self.calls)
        self.assertIn(("move", "12", "open"), self.calls)
        self.assertFalse([e for e in self.echoed if e[:3] == ("tests", "flaky", "add")])
        self.assertEqual(self.plans, [])
        result = self.result()
        self.assertIn(f"The dev branch moved from {HEAD[:10]} to {NEW[:10]}", result)

    def test_a_failure_between_publication_and_release_resumes_the_plan_and_branch(self):
        self.arc(**{"py:a": "failed", "py:f1": "passed"})
        self.files = {"py:a": "tests/a.py"}
        self.mark("py:a", "py:f1")
        self.fail_release = 1
        self.flow.run_as_agent(12, {self.repair.TYPE: self.repair.run})
        self.assertEqual(self.calls[-1][:3], ("move", "12", "blocked"))
        self.assertEqual(len(self.plans), 1)
        state = self.task["fields"]["repair_state"]
        self.assertEqual((state["kind"], state["chain"], state["land"], state["off"]),
                         ("chain", "chain/repair-12", 40, ["py:f1"]))
        self.assertTrue(state["published"])
        self.assertEqual(self.release_calls, 1)
        self.head = NEW  # dev advances while the task waits to be opened again
        self.flow.slot_for = lambda *a: Path("slot12")
        self.assertEqual(self.prepare(), {"cwd": "slot12", "input": "tests-repair"})  # the published plan resumes
        self.assertFalse([e for e in self.echoed if e[:2] == ("arc", "request")])  # no new request
        self.repair.run(12)  # opened again: the same plan and branch at its commit, then released
        self.assertEqual(len(self.plans), 1)  # not planned twice
        self.assertEqual(self.release_calls, 2)
        self.assertEqual(len([g for g in self.gits if g[:2] == ("commit", "-q")]), 1)  # the clear committed once
        self.assertEqual(self.gits.count(("push", "-q", "origin", "HEAD:refs/heads/chain/repair-12")), 1)
        self.assertNotIn(("push", "-q", "origin", f"{NEW}:refs/heads/chain/repair-12"), self.gits)
        self.assertIn(("move", "12", "done"), self.calls)

    def test_a_plan_refused_before_publication_keeps_only_a_reconcilable_intent_and_no_branch(self):
        self.arc(**{"py:a": "failed"})
        self.files = {"py:a": "tests/a.py"}
        self.mark("py:a")
        self.fail_plan = True
        self.flow.run_as_agent(12, {self.repair.TYPE: self.repair.run})
        self.assertEqual(self.calls[-1][:3], ("move", "12", "blocked"))
        state = self.task["fields"]["repair_state"]
        self.assertEqual((state["kind"], state["planned"], state["published"]), ("planning", False, False))
        self.assertFalse([e for e in self.echoed if e[:3] == ("tests", "perma", "clear")])
        self.assertFalse([e for e in self.echoed if e[:2] == ("pr", "open")])
        self.assertFalse([g for g in self.gits if g[0] in ("push", "commit", "add")])

    def test_a_failed_metadata_merge_resumes_without_committing_or_opening_again(self):
        self.arc(**{"py:f1": "passed"})
        self.mark("py:f1")
        self.fail_merge = 1
        self.flow.run_as_agent(12, {self.repair.TYPE: self.repair.run})
        self.assertEqual(self.calls[-1][:3], ("move", "12", "blocked"))
        state = self.task["fields"]["repair_state"]
        self.assertEqual((state["kind"], state["pr"], state["off"]),
                         ("metadata", "https://example.test/pr/1", ["py:f1"]))
        self.assertEqual(len([e for e in self.echoed if e[:2] == ("pr", "open")]), 1)
        self.repair.run(12)
        self.assertEqual(len([e for e in self.echoed if e[:2] == ("pr", "open")]), 1)  # not opened twice
        self.assertEqual(len([g for g in self.gits if g[:2] == ("commit", "-q")]), 1)  # committed once
        self.assertEqual(len(self.merged), 2)  # tried again, merged
        self.assertEqual(self.calls[-1], ("move", "12", "done"))
        result = self.result()
        self.assertIn("Off perma red via PR https://example.test/pr/1: py:f1.", result)

    def test_interruption_after_the_first_work_task_reconciles_drafts_and_plans_again(self):
        self.arc(**{"py:a": "failed"})
        self.files = {"py:a": "tests/a.py"}
        self.fail_plan = "partial"
        self.flow.run_as_agent(12, {self.repair.TYPE: self.repair.run})
        self.assertEqual(self.calls[-1][:3], ("move", "12", "blocked"))
        intent = self.task["fields"]["repair_state"]
        self.assertEqual((intent["kind"], intent["planned"], intent["published"]), ("planning", False, False))
        self.assertEqual([t["status"] for t in self.works], ["draft"])  # a stranded draft with repair_tests
        self.assertEqual(intent["plan"]["tasks"][0]["tests"], ["py:a"])
        self.fail_plan = False
        self.repair.run(12)
        self.assertEqual(self.plan_attempts, 2)
        self.assertEqual(len(self.plans), 1)  # one complete plan made after reconciling
        self.assertIn(("move", "77", "dropped", "--reason", "repair plan reconciled"), self.calls)
        self.assertEqual([t["status"] for t in self.works], ["dropped"])  # never stays busy for taken()
        self.assertIn(("release", "40"), self.calls)
        self.assertEqual(self.calls[-1], ("move", "12", "done"))

    def test_dev_moving_before_publication_restarts_actualization_and_drops_the_drafts(self):
        self.task["fields"]["tests"] = ["py:a", "py:f1"]
        self.arc(**{"py:a": "failed", "py:f1": "passed"})
        self.files = {"py:a": "tests/a.py"}
        self.mark("py:f1")
        self.fail_plan = "partial"
        self.flow.run_as_agent(12, {self.repair.TYPE: self.repair.run})
        self.assertEqual(self.task["fields"]["repair_state"]["kind"], "planning")
        self.head = NEW  # dev moves before the planned branch was published
        self.works[0]["fields"]["repair_tests"] = ["py:a"]
        self.assertEqual(self.repair.prepare({"task": self.task}), {"wait": "ARC request 6 queued"})
        self.assertIn(("move", "77", "dropped", "--reason", "repair plan reconciled"), self.calls)
        self.assertIn(("field", "12", "repair_state", "--remove"), self.calls)
        self.assertNotIn("repair_state", self.task["fields"])
        self.assertIn(("arc", "request", "--commit", NEW, "--id", "py:a", "--id", "py:f1",
                       "--explicit", "--budget", "auto", "--json"),
                      self.echoed)
        self.assertFalse([e for e in self.echoed if e[:3] == ("tests", "perma", "clear")])  # no clear on drift
        self.assertFalse([g for g in self.gits if g[0] == "push"])

    def test_a_replacement_mark_is_never_cleared_before_publication(self):
        self.arc(**{"py:a": "failed", "py:f1": "passed"})
        self.files = {"py:a": "tests/a.py"}
        self.mark("py:f1")
        self.fail_plan = True
        self.flow.run_as_agent(12, {self.repair.TYPE: self.repair.run})
        self.assertEqual(self.task["fields"]["repair_state"]["kind"], "planning")
        self.marks[0]["why"] = "a replacement failure"  # the mark changed after it was classified
        self.fail_plan = False
        self.flow.run_as_agent(12, {self.repair.TYPE: self.repair.run})
        self.assertEqual(self.calls[-1][:3], ("move", "12", "blocked"))
        self.assertIn("perma red mark of py:f1 changed", self.calls[-1][4])
        self.assertFalse([e for e in self.echoed if e[:3] == ("tests", "perma", "clear")])
        self.assertFalse([g for g in self.gits if g[0] in ("push", "commit", "add")])

    def test_metadata_clear_with_a_deferred_red_does_not_claim_no_red_remains(self):
        self.arc(**{"py:f1": "passed", "py:a": "failed", "py:s": "skipped"})
        self.mark("py:f1")
        self.works = [{"status": "work", "fields": {"repair_tests": ["py:a"]}}]
        self.repair.run(12)
        self.assertEqual(self.plans, [])
        self.assertEqual(len(self.merged), 1)
        result = self.result()
        self.assertNotIn("No red test left", result)
        self.assertIn("No new chain; off perma red via PR https://example.test/pr/1.", result)
        self.assertIn("Already given to a work task (left out): py:a (failed).", result)
        self.assertIn("Not confirmed (left as they are): py:s (skipped).", result)

    def test_a_large_all_pass_batch_keeps_ids_off_argv_and_completes(self):
        ids = [f"py:long_{i}_" + "x" * 50 for i in range(300)]
        self.task["fields"]["tests"] = ids
        self.arc(**{i: "passed" for i in ids})
        self.marks = [{"id": i, "file": "x", "since": "abc1234567890", "why": "failed in a filler"} for i in ids]
        self.repair.run(12)
        self.assertEqual(self.plans, [])
        self.assertEqual(len(self.merged), 1)
        self.assertEqual(self.calls[-1], ("move", "12", "done"))
        self.assertEqual(self.marks, [])
        for raw in self.raw_calls + self.raw_echoed:
            text = " ".join(map(str, raw))
            self.assertLess(len(text), 1000, text[:120])
            self.assertNotIn(ids[0], text)
        self.assertIn("off perma red via PR https://example.test/pr/1", self.result())
        self.assertIn(ids[-1], self.result())

    def test_a_large_single_file_red_batch_keeps_ids_off_argv_and_plans_them(self):
        ids = [f"py:long_{i}_" + "x" * 50 for i in range(300)]
        self.task["fields"]["tests"] = ids
        self.arc(**{i: "failed" for i in ids})
        self.files = {i: "tests/a.py" for i in ids}
        self.repair.run(12)
        (plan,) = self.plans
        self.assertEqual(plan["tasks"][0]["tests"], sorted(ids))
        self.assertGreater(len(plan["tasks"][0]["body"]), 10000)
        for raw in self.raw_calls + self.raw_echoed:
            text = " ".join(map(str, raw))
            self.assertLess(len(text), 1000, text[:120])
            self.assertNotIn(ids[0], text)
        self.assertEqual(self.calls[-1], ("move", "12", "done"))

    def test_merge_pr_verifies_the_mark_base_and_branch_on_retries_too(self):
        self.repair.merge_pr = self.real_merge_pr
        view = {"body": "<!-- echo-pr: branch=repair/12 -->", "headRefName": "repair/12",
                "baseRefName": "develop", "headRefOid": HEAD, "state": "OPEN",
                "mergeCommit": {"oid": "b" * 40}}
        calls = []

        def gh(api, *args, **kw):
            calls.append(args)
            out = lambda text="", rc=0, err="": types.SimpleNamespace(returncode=rc, stdout=text, stderr=err)
            if args[:2] == ("pr", "view"):
                return out(json.dumps(view))
            if args[:2] == ("pr", "merge"):
                view["state"] = "MERGED"
                return out("merged")
            return out("", 1, "no")
        self.flow.prgh = types.SimpleNamespace(run=gh)
        pushed = []
        def git_code(*a, cwd):
            if a[:1] == ("ls-remote",):
                return (0, f"{HEAD}\trefs/heads/repair/12", "") if not pushed else (0, "", "")
            pushed.append(a)
            return 0, "", ""
        self.flow.git_code = git_code
        self.perma_verify_rc = 1
        with self.assertRaisesRegex(self.flow.FlowError, "pr verify"):
            self.repair.merge_pr(Path("slot12"), "https://example.test/pr/1", "repair/12", "develop", HEAD)
        self.assertFalse([c for c in calls if c[:2] == ("pr", "merge")])
        self.perma_verify_rc = 0
        view["baseRefName"] = "main"
        with self.assertRaisesRegex(self.flow.FlowError, "base 'main' is not 'develop'"):
            self.repair.merge_pr(Path("slot12"), "https://example.test/pr/1", "repair/12", "develop", HEAD)
        view["baseRefName"] = "develop"
        self.assertEqual(self.repair.merge_pr(Path("slot12"), "https://example.test/pr/1", "repair/12", "develop",
                                              HEAD), "b" * 40)
        self.assertEqual([c[:2] for c in calls], [("pr", "view"), ("pr", "view"), ("pr", "merge"), ("pr", "view")])
        self.assertEqual(self.repair.merge_pr(Path("slot12"), "https://example.test/pr/1", "repair/12", "develop",
                                              HEAD), "b" * 40)  # already merged, still verified
        self.assertEqual([c[:2] for c in calls].count(("pr", "merge")), 1)
        self.assertIn(("pr", "verify", "https://example.test/pr/1"), self.echoed)
        merge = next(c for c in calls if c[:2] == ("pr", "merge"))
        self.assertNotIn("--delete-branch", merge)  # a newer gh would remove the slot's worktree holding the branch
        # origin's branch goes here, once, only while it is still at the merged head
        self.assertEqual(pushed, [("push", "-q", f"--force-with-lease=refs/heads/repair/12:{HEAD}", "origin",
                                   ":refs/heads/repair/12")])

    def test_slot_release_is_guarded_by_reservation_and_a_failure_retains_recovery_state(self):
        self.arc(**{"py:f1": "passed"})
        self.mark("py:f1")
        self.slot_release_rc = 1
        self.flow.run_as_agent(12, {self.repair.TYPE: self.repair.run})
        self.assertEqual(self.calls[-1][:3], ("move", "12", "blocked"))
        self.assertIn("could not be released", self.calls[-1][4])
        self.assertIn("repair_state", self.task["fields"])  # retained for the retry
        self.assertIn("slot", self.task["fields"])
        release = next(e for e in self.raw_echoed if e[:2] == ("slots", "release"))
        self.assertEqual(release[release.index("--expect-task") + 1:], ("repair12", "--expect-branch", "repair/12"))
        self.assertEqual(release[2:4], ("--slot", "slot12"))  # by its number, whether its folder is there or not
        self.slot_release_rc = 0
        self.repair.run(12)
        self.assertNotIn("repair_state", self.task["fields"])
        self.assertEqual(self.calls[-1], ("move", "12", "done"))

    def test_a_slot_taken_by_another_task_is_left_alone(self):
        self.arc(**{"py:f1": "passed"})
        self.mark("py:f1")
        self.slot_release_rc = 3  # slots: free or another reservation: left it
        self.repair.run(12)
        self.assertEqual(self.calls[-1], ("move", "12", "done"))
        release = next(e for e in self.raw_echoed if e[:2] == ("slots", "release"))
        self.assertIn("--expect-task", release)
        self.assertIn("--expect-branch", release)

    def test_an_unstamped_explicit_report_from_an_older_service_is_refused(self):
        self.arc(**{"py:f1": "passed"})
        self.mark("py:f1")
        del self.req["report_version"]
        self.flow.run_as_agent(12, {self.repair.TYPE: self.repair.run})
        self.assertEqual(self.calls[-1][:3], ("move", "12", "blocked"))
        self.assertIn("explicit report proof", self.calls[-1][4])
        self.assertFalse([e for e in self.echoed if e[:3] == ("tests", "flaky", "add")])
        self.assertFalse([e for e in self.echoed if e[:3] == ("tests", "perma", "clear")])

    def test_a_stored_request_not_of_the_task_s_selection_now_is_never_used_and_the_source_now_is_asked(self):
        """A request is the task's only as it was selected: its number with its tests, from the source as it is."""
        self.task["fields"]["tests"] = ["py:a"]
        self.arc(**{"py:a": "failed"})
        self.task["fields"]["tests"] = ["py:a", "py:b"]  # the source edited while the request waited
        self.assertEqual(self.prepare(), {"wait": "ARC request 6 queued"})
        self.assertEqual((self.req["tests"], self.task["fields"]["request"]), (["py:a", "py:b"], 6))
        self.assertEqual(self.task["fields"]["request_selection"],
                         {"request": 6, "given": ["py:a", "py:b"], "tests": ["py:a", "py:b"]})
        self.req = {**self.req, "tests": ["py:other"], "state": "done", "results": {"py:other": "passed"},
                    "report_version": 1}  # ARC lost request 6 and gave its number to another
        self.assertEqual(self.prepare(), {"wait": "ARC request 7 queued"})
        self.assertEqual(self.req["tests"], ["py:a", "py:b"])
        del self.task["fields"]["request_selection"]  # a request saved before the selection was kept
        self.assertEqual(self.prepare(), {"wait": "ARC request 8 queued"})
        self.assertEqual(self.task["fields"]["request_selection"]["request"], 8)
        self.assertEqual(self.prepare(), {"wait": "ARC request 8 queued"})  # now it is the task's: waited for
        self.assertFalse([c for c in self.calls if c[0] == "move"])  # never blocked for it
        self.assertEqual(self.taken, [5])  # its own old one taken; another's number (6) and an unselected one never

    def test_a_source_edited_before_the_session_restarts_actualization(self):
        self.task["fields"]["tests"] = ["py:a"]
        self.arc(**{"py:a": "failed"})
        self.files = {"py:a": "tests/a.py"}
        self.task["fields"]["tests"] = ["py:a", "py:b"]
        self.repair.run(12)
        self.assertEqual(self.plans, [])  # py:b was never run: nothing planned from the old selection
        self.assertIn(("field", "12", "request", "--remove"), self.calls)
        self.assertIn(("field", "12", "request_selection", "--remove"), self.calls)
        self.assertIn(("move", "12", "open"), self.calls)
        self.assertIn("the task's reds changed since ARC request 5 was selected: actualizing again.", self.result())

    def test_a_null_or_badly_shaped_tests_field_is_refused(self):
        for bad in (None, "py:f1", ["py:f1", ""], ["py:f1", "py:f2\npy:f3"], [" py:f1"]):
            self.task["fields"]["tests"] = bad
            with self.assertRaisesRegex(self.flow.FlowError, "list of test ids"):
                self.repair.given(self.task)

    def test_a_live_task_of_another_plan_on_the_label_blocks_reconciliation(self):
        self.works.append({"id": 99, "type": "work", "status": "draft", "labels": ["chain:repair-12"],
                           "fields": {"repair_tests": ["py:z"], "plan_token": "another"}})
        self.arc(**{"py:a": "failed"})
        self.files = {"py:a": "tests/a.py"}
        self.flow.run_as_agent(12, {self.repair.TYPE: self.repair.run})
        self.assertEqual(self.calls[-1][:3], ("move", "12", "blocked"))
        self.assertIn("not of this repair plan", self.calls[-1][4])
        self.assertEqual(self.works[0]["status"], "draft")  # another plan's live task is never touched
        self.assertFalse([c for c in self.calls if c[0] == "release"])

    def test_a_published_chain_branch_deleted_before_release_blocks_the_release(self):
        self.arc(**{"py:a": "failed", "py:f1": "passed"})
        self.files = {"py:a": "tests/a.py"}
        self.mark("py:f1")
        self.fail_release = 1
        self.flow.run_as_agent(12, {self.repair.TYPE: self.repair.run})
        self.assertEqual(self.release_calls, 1)
        self.remote.pop("chain/repair-12", None)  # the published branch is gone before the release
        self.flow.run_as_agent(12, {self.repair.TYPE: self.repair.run})
        self.assertEqual(self.calls[-1][:3], ("move", "12", "blocked"))
        self.assertIn("deleted or replaced", self.calls[-1][4])
        self.assertEqual(self.release_calls, 1)  # never released an unverified chain

    def test_post_merge_notifications_fail_and_block_before_marks_are_reported_cleared(self):
        self.arc(**{"py:f1": "passed"})
        self.mark("py:f1")
        self.flow.merged_dev = lambda name, commit: {"refresh": "boom"}
        self.flow.run_as_agent(12, {self.repair.TYPE: self.repair.run})
        self.assertEqual(self.calls[-1][:3], ("move", "12", "blocked"))
        self.assertIn("post-merge notifications failed", self.calls[-1][4])
        state = self.task["fields"]["repair_state"]
        self.assertEqual((state["published"], state["merged"], state.get("notified")), (True, True, None))
        self.assertFalse([c for c in self.calls if c[:3] == ("section", "12", "result")])  # not reported cleared
        self.flow.merged_dev = lambda name, commit: self.notified.append((name, commit)) or {}
        self.repair.run(12)
        self.assertEqual(self.calls[-1], ("move", "12", "done"))
        result = self.result()
        self.assertIn("Off perma red via PR https://example.test/pr/1: py:f1.", result)

    # --- prepare: the reds through ARC, then the slot ---

    def prepare(self):
        return self.repair.prepare({"task": self.task})

    def test_prepare_asks_arc_explicitly_to_run_the_perma_red_tests_at_the_dev_head_and_waits(self):
        del self.task["fields"]["request"]
        self.perma_file = "\ufeff" + json.dumps({"py:a": {}, "py:busy": {}, "py:b": {}})  # BOM allowed; busy left out
        self.works = [{"status": "work", "fields": {"repair_tests": ["py:busy"]}}]
        self.assertEqual(self.prepare(), {"wait": "ARC request 5 queued"})
        self.assertIn(("ls-tree", HEAD, "--", PERMA), self.gits)
        self.assertIn(("show", f"{HEAD}:{PERMA}"), self.gits)
        self.assertIn(("arc", "request", "--commit", HEAD, "--id", "py:a", "--id", "py:b",
                       "--explicit", "--budget", "auto", "--json"),
                      self.echoed)
        self.assertIn(("field", "12", "request", "5"), self.calls)
        self.assertNotIn("slot", [c[1] for c in self.calls if c[0] == "field"])  # no slot is held while it waits

    def test_prepare_takes_the_given_tests_as_the_reds(self):
        del self.task["fields"]["request"]
        self.perma_file = json.dumps({"py:perma": {}})  # the field tests are the reds: perma red is not read
        self.task["fields"]["tests"] = ["py:x", "py:y", "py:x"]
        self.prepare()
        self.assertIn(("arc", "request", "--commit", HEAD, "--id", "py:x", "--id", "py:y",
                       "--explicit", "--budget", "auto", "--json"),
                      self.echoed)
        self.assertNotIn("show", [g[0] for g in self.gits])  # the perma red file is not read
        self.assertNotIn("ls-tree", [g[0] for g in self.gits])

    def test_a_given_red_a_work_task_still_going_got_is_not_requested(self):
        del self.task["fields"]["request"]
        self.works = [{"status": "work", "fields": {"repair_tests": ["py:x"]}}]
        self.task["fields"]["tests"] = ["py:x", "py:y"]
        self.prepare()
        self.assertIn(("arc", "request", "--commit", HEAD, "--id", "py:y",
                       "--explicit", "--budget", "auto", "--json"), self.echoed)

    def test_a_request_without_the_reds_busy_when_it_was_made_is_still_the_task_s_on_the_next_prepare(self):
        """The request holds the reds less the busy ones, as selected: never refused for the one left out; one whose
        tests are not the ones selected is not the task's and the source is asked anew."""
        del self.task["fields"]["request"]
        self.works = [{"status": "work", "fields": {"repair_tests": ["py:x"]}}]
        self.task["fields"]["tests"] = ["py:x", "py:y"]
        self.assertEqual(self.prepare(), {"wait": "ARC request 5 queued"})
        self.assertEqual((self.req["tests"], self.task["fields"]["request"]), (["py:y"], 5))
        self.works = []  # py:x given back meanwhile: the request stands, py:x waits for the next repair
        self.assertEqual(self.prepare(), {"wait": "ARC request 5 queued"})
        self.assertEqual(len([e for e in self.echoed if e[:2] == ("arc", "request")]), 1)
        self.req["tests"] = ["py:y", "py:z"]
        self.assertEqual(self.prepare(), {"wait": "ARC request 6 queued"})
        self.assertEqual(self.req["tests"], ["py:x", "py:y"])  # py:x is not busy now

    def test_a_large_given_batch_travels_in_a_file_not_on_the_command_line(self):
        del self.task["fields"]["request"]
        ids = [f"py:long_{i}_" + "x" * 50 for i in range(300)]
        self.task["fields"]["tests"] = ids
        self.prepare()
        request = next(e for e in self.raw_echoed if e[:2] == ("arc", "request"))
        self.assertIn("--ids-file", request)
        self.assertNotIn(ids[0], request)
        self.assertLess(len(" ".join(request)), 500)

    def test_prepare_refuses_a_field_tests_that_is_no_list_of_ids(self):
        del self.task["fields"]["request"]
        self.task["fields"]["tests"] = "py:x"
        with self.assertRaisesRegex(self.flow.FlowError, "list of test ids"):
            self.prepare()

    def test_prepare_waits_while_the_request_is_not_done_and_says_why(self):
        self.perma_file = json.dumps({"py:a": {}})
        self.req = {"id": 5, "state": "queued", "commit": HEAD, "tests": ["py:a"], "results": {}, "error": None,
                    "waits": "no slot tagged ARC", "explicit": True, "tests_api": 3}
        self.selected()
        self.assertEqual(self.prepare(), {"wait": "ARC request 5 queued: no slot tagged ARC"})
        self.assertNotIn("request", [a[1] for a in self.echoed if a[0] == "arc"])  # the same request, not a new one

    def test_a_request_error_blocks_and_opened_again_the_task_asks_anew(self):
        self.task["fields"]["tests"] = ["py:a"]  # given reds: opened again it has something to ask
        self.req = {"id": 5, "state": "done", "commit": HEAD, "tests": ["py:a"], "results": {}, "waits": None,
                    "error": "the run was lost 3 times", "explicit": True, "tests_api": 3}
        self.selected()
        self.assertEqual(self.prepare(), {"block": f"ARC request 5 at {HEAD[:10]}: the run was lost 3 times"})
        self.assertIn(("field", "12", "request", "--remove"), self.calls)
        self.assertEqual(self.taken, [5])  # the task is done with it: taken from ARC
        self.assertEqual(self.prepare(), {"wait": "ARC request 6 queued"})  # the stored field went; a new request
        self.assertIn(("arc", "request", "--commit", HEAD, "--id", "py:a",
                       "--explicit", "--budget", "auto", "--json"), self.echoed)
        self.assertIn(("field", "12", "request", "6"), self.calls)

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

    def test_a_perma_red_map_with_a_bad_value_is_reported(self):
        del self.task["fields"]["request"]
        self.perma_file = json.dumps({"py:a": "why"})
        with self.assertRaisesRegex(self.flow.FlowError, "no perma red map"):
            self.prepare()

    def test_an_absent_perma_file_is_no_marks_and_an_unreadable_ref_is_an_error(self):
        del self.task["fields"]["request"]
        self.perma_present = False
        self.flow.slot_for = lambda *a: Path("slot12")
        self.assertEqual(self.prepare(), {"cwd": "slot12", "input": "tests-repair"})
        self.assertNotIn("show", [g[0] for g in self.gits])  # absent: never read
        self.perma_bad_ref = True
        self.perma_present = True
        with self.assertRaisesRegex(self.flow.FlowError, "bad ref"):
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
        r = self.step("prepare")  # no test adapter: there are no reds to run
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("block", json.loads(r.stdout))

    def test_finish_does_nothing(self):
        r = self.step("finish")
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)


class RepairChainTests(TestCase):
    """The repair's plan made by the real `flow.plan`."""
    tags = ("cpu-low", "disk-low")

    def test_no_critic_with_matt_flow_s_setting_on_and_the_tests_stay_bound(self):
        p = self.project(units=["tests-repair"], local={"requires": {"tests-repair": ">=1", "matt-flow": ">=1"},
                                                        "configure": {"matt-flow": {"critic": True}}})
        repair = module("tests-repair.repair")
        repair.bind(p.api("tests-repair"))
        flow = repair.flow
        self.assertTrue(flow.settings()["critic"])
        tid = flow.tasks("add", "Repair red tests", "--type", "tests-repair", "--field", "slot=s")["id"]
        plan = {"name": f"repair-{tid}", "title": f"Repair red tests (#{tid})", "unit": "u", "token": "abc",
                "tasks": [{"key": f"f{n}", "title": f"Fix {n}", "model_tag": "medium", "body": "Fix them.",
                           "tests": tests} for n, tests in enumerate((["py:a", "py:b"], ["py:c"]), 1)]}
        state = {"kind": "planning", "planned": False, "published": False, "token": "abc", "name": plan["name"],
                 "chain": f"chain/{plan['name']}", "label": f"chain:{plan['name']}", "plan": plan}
        repair.plan_and_record(tid, state)
        self.assertEqual((state["kind"], state["planned"]), ("chain", True))
        chain = flow.tasks("list", "--label", f"chain:repair-{tid}")
        works = sorted((t for t in chain if t["type"] == "work"), key=lambda t: t["id"])
        self.assertNotIn("matt-flow-plan-critic", {t["type"] for t in chain})
        self.assertEqual([(t["fields"]["repair_tests"], t["deps"]) for t in works], [(["py:a", "py:b"], []), (["py:c"], [])])
        self.assertEqual(repair.taken(), {"py:a", "py:b", "py:c"})


if __name__ == "__main__":
    unittest.main()
