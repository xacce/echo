"""arc: the queue in the clone's store, serve's tick on the slots tagged ARC, a run of the tests unit in the borrowed
slot's worktree and its results, a lost run, and the task type arc through its steps and through the runner."""
import json
import os
from pathlib import Path
from unittest import mock

from echo.testkit import stand_registry, TestCase, module

arc_ = module("arc.arc")

# The project's stand-in adapter (tests:adapters): tests are lines `ID` in *.fake files; FAKE_FAIL fails ids.
FAKE = """import json, os, subprocess
from pathlib import Path


def fake(api, argv):
    folder = argv[1]
    files = subprocess.run(["git", "ls-files", "--", "*.fake"], cwd=folder, capture_output=True,
                           text=True).stdout.split()
    tests = [(f, t) for f in files for t in (Path(folder) / f).read_text().split()]
    if argv[0] == "list":
        print(json.dumps([{"id": t, "file": f, "tags": []} for f, t in tests]))
        return 0
    with open(os.environ["FAKE_WHERE"], "w") as w:
        w.write(folder)
    fail = os.environ.get("FAKE_FAIL", "").split(",")
    ids = Path(argv[2]).read_text().split()
    Path(argv[3]).write_text(json.dumps({i: {"result": "failed" if i in fail else "passed", "seconds": 0.1}
                                         for i in ids}))
    return 0


def callback(api, argv):
    import sys
    d = json.load(sys.stdin)
    print(argv[0], d["task"]["fields"]["data"], d["request"]["results"])
    return d["task"]["fields"]["data"].get("fail", 0)
"""


class ArcTests(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.p = self.project(units=["arc"], files={"_echo/local/src/tools.py": FAKE, "a.fake": "t1\nt2\nt3\n"},
                              local={"requires": {"arc": ">=1", "tests": ">=1"},
                                     "commands": {"fake": "tools:fake", "cb": "tools:callback"},
                                     "contrib": {"tests:adapters": [{"id": "fake",
                                                                     "value": {"name": "fake", "command": "fake"}}]},
                                     "configure": {"slots": {"count": 2, "tags": {"ARC": [2]}},
                                                   "runner": {"poll_seconds": 0.2}}})
        stand_registry(self.p, {}, ["arc"])
        self.head = self.p.git("rev-parse", "HEAD")
        self.where = self.p.tmp / "where.txt"
        self.api = self.p.api("arc")
        self.started = []
        patcher = mock.patch.object(arc_, "start_run", lambda api, n: self.started.append(n))
        patcher.start()
        self.addCleanup(patcher.stop)

    def echo(self, *args, ok=True, input=None, **env) -> str:
        r = self.p.run(*args, input=input, env={"FAKE_WHERE": str(self.where), **env})
        self.assertEqual(r.returncode == 0, ok, f"{args}: {r.stdout}{r.stderr}")
        return (r.stdout if ok else r.stdout + r.stderr).strip()

    def init_slots(self):
        self.echo("slots", "init")

    def req(self, n: int) -> dict:
        return arc_.load(self.api, n)

    def put(self, n: int, **changes) -> None:
        with arc_.changing(self.api, n) as r:
            r.update(changes)

    # --- the queue ---

    def test_requests_queue_in_the_clone_store_numbered_on_the_callers_set(self):
        self.assertEqual(self.echo("arc", "request", "--commit", "HEAD", "--id", "fake:t1", "--id", "fake:t2",
                                   "--id", "fake:t1"), "1")
        two = json.loads(self.echo("arc", "request", "--commit", self.head[:8], "--id", "fake:t3", "--json"))
        self.assertEqual(two["id"], 2)
        one = self.req(1)
        self.assertEqual((one["tests"], one["commit"], one["state"]), (["fake:t1", "fake:t2"], self.head, "queued"))
        self.assertEqual(one["build"], str(self.p.set_path))
        common = Path(self.p.git("rev-parse", "--path-format=absolute", "--git-common-dir"))
        self.assertTrue((common / "echo/data/arc/requests/1.json").is_file())
        self.assertEqual([r["id"] for r in json.loads(self.echo("arc", "list", "--json"))], [2, 1])
        self.assertIn("no such commit: nope", self.echo("arc", "request", "--commit", "nope", "--id", "x", ok=False))
        with self.assertRaisesRegex(arc_.ArcError, "at least one test id"):
            arc_.request(self.api, "HEAD", [])

    # --- serve: tick and a run ---

    def test_tick_runs_the_oldest_on_an_arc_slot_its_run_reports_per_test_and_frees_the_slot(self):
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1", "fake:t2", "fake:t3"])
        arc_.request(self.api, "HEAD", ["fake:t1"])
        arc_.tick(self.api)
        slot = self.p.tmp / "project.slots" / "2"
        one, two = self.req(1), self.req(2)
        self.assertEqual((one["state"], one["slot"], Path(one["path"]).resolve()), ("starting", 2, slot.resolve()))
        self.assertEqual(two["state"], "queued")
        self.assertIn("all slots of the tag ARC are taken", two["waits"])
        self.assertEqual(self.started, [1])
        env = dict(os.environ, FAKE_WHERE=str(self.where), FAKE_FAIL="t2", ECHO_TESTS_NOT="very-slow")
        with mock.patch.object(os, "environ", env):
            arc_.execute(self.api, 1)
        one = self.req(1)
        self.assertIsNone(one["error"], one["error"])
        self.assertEqual((one["state"], one["slot"]), ("done", None))
        self.assertEqual(Path(self.where.read_text()).resolve(), slot.resolve())  # the slot's worktree, not this one
        self.assertEqual(one["results"], {"fake:t1": "passed", "fake:t2": "failed", "fake:t3": "passed"})
        self.assertIn("failed: fake:t2", Path(one["log"]).read_text(encoding="utf-8"))
        self.assertIn("2 passed, 1 failed (fake:t2)", arc_.summary(one))
        self.assertIn("slot 2 [ARC Work]: free", self.echo("slots", "status"))
        arc_.tick(self.api)
        self.assertEqual((self.req(2)["state"], self.req(2)["slot"]), ("starting", 2))

    # --- background requests ---

    def test_a_background_request_says_so_in_the_cli_and_a_plain_one_does_not(self):
        self.assertEqual(self.echo("arc", "request", "--commit", "HEAD", "--id", "fake:t1", "--background"), "1")
        self.assertEqual(self.echo("arc", "request", "--commit", "HEAD", "--id", "fake:t2"), "2")
        self.assertEqual(arc_.request(self.api, "HEAD", ["fake:t3"], background=True), 3)
        self.assertEqual([self.req(n)["background"] for n in (1, 2, 3)], [True, False, True])
        self.assertTrue(json.loads(self.echo("arc", "show", "1"))["background"])
        self.assertFalse(json.loads(self.echo("arc", "show", "2"))["background"])
        listed = self.echo("arc", "list").splitlines()
        self.assertEqual(["background" in line for line in listed], [True, False, True])  # newest first
        self.assertFalse(arc_.is_background({"id": 4}))  # a request made before the key is a foreground one

    def test_a_background_request_waits_while_any_other_request_is_queued(self):
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1"], background=True)
        arc_.request(self.api, "HEAD", ["fake:t2"])
        arc_.request(self.api, "HEAD", ["fake:t3"], background=True)
        arc_.tick(self.api)
        self.assertEqual(self.started, [2])  # the foreground one passes the older background ones
        self.assertEqual([self.req(n)["state"] for n in (1, 2, 3)], ["queued", "starting", "queued"])
        self.finish(2)
        arc_.tick(self.api)  # no foreground one is queued any more: the oldest background one starts, in order
        self.assertEqual(self.started, [2, 1])
        self.assertEqual([self.req(n)["state"] for n in (1, 3)], ["starting", "queued"])
        self.assertIn("all slots of the tag ARC are taken", self.req(3)["waits"])

    def finish(self, n: int) -> None:
        """Request N's run ended: done, its slot free."""
        arc_.free(self.api, self.req(n)["slot"])
        self.put(n, state="done", slot=None, path=None)

    def test_a_foreground_request_waiting_for_a_slot_is_never_passed_by_a_background_one(self):
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1"], background=True)
        arc_.tick(self.api)
        self.put(1, state="running")  # a background run holds the one ARC slot
        arc_.request(self.api, "HEAD", ["fake:t2"], background=True)
        arc_.request(self.api, "HEAD", ["fake:t3"])
        with arc_.store(self.api).lock(key="run-1"):  # its run is alive
            arc_.tick(self.api)
            arc_.tick(self.api)
        self.assertEqual(self.started, [1])
        self.assertEqual(self.req(1)["state"], "running")  # never preempted
        self.assertIn("all slots of the tag ARC are taken", self.req(3)["waits"])
        self.assertEqual((self.req(2)["state"], self.req(2)["waits"]), ("queued", arc_.FIRST))
        self.finish(1)
        arc_.tick(self.api)  # the slot it frees is the foreground request's, not the older background one's
        self.assertEqual(self.started, [1, 3])
        self.assertEqual((self.req(3)["state"], self.req(2)["state"]), ("starting", "queued"))

    def test_a_background_request_starts_on_a_free_slot_when_no_other_request_waits(self):
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1"], background=True)
        arc_.tick(self.api)
        self.assertEqual((self.started, self.req(1)["state"], self.req(1)["slot"]), ([1], "starting", 2))

    def test_a_background_run_borrows_no_parallel_slots_and_a_foreground_one_may(self):
        self.init_slots()
        seen = []
        real = self.api.run

        def spy(unit, command, args, **kw):
            seen.append((unit, command, list(args)))
            return real(unit, command, args, **kw)
        for background, ids in ((True, ["fake:t1"]), (False, ["fake:t2"])):
            n = arc_.request(self.api, "HEAD", ids, background=background)
            arc_.tick(self.api)
            with mock.patch.object(self.api, "run", spy):
                arc_.execute(self.api, n)
            self.assertEqual(self.req(n)["state"], "done")
        self.assertEqual(seen, [("tests", "run", ["--parallel", "0", "--id", "fake:t1"]),
                                ("tests", "run", ["--id", "fake:t2"])])

    def test_only_a_result_line_naming_a_test_of_the_request_names_it(self):
        got = arc_.results_of(["fake:t1"], 1, "too-slow: over the limit\ntoo-slow: fake:t1 (9s > 5s)\nfailed: x:y\n")
        self.assertEqual(got, {"fake:t1": "too-slow"})
        with self.assertRaisesRegex(arc_.ArcError, r"naming none of the tests \(exit 2\): tests: no such test"):
            arc_.results_of(["fake:t1"], 2, "tests: no such test fake:t1")

    def test_a_run_that_cannot_run_is_the_requests_error_and_frees_its_slot(self):
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1"])
        arc_.tick(self.api)
        self.put(1, build=str(self.p.tmp / "gone.json"))
        arc_.execute(self.api, 1)
        one = self.req(1)
        self.assertEqual((one["state"], one["slot"]), ("done", None))
        self.assertIn("no set", one["error"])
        self.assertIn("slot 2 [ARC Work]: free", self.echo("slots", "status"))

    def test_a_lost_run_is_queued_again_then_an_error_and_a_held_one_is_not_lost(self):
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1"])
        arc_.tick(self.api)
        self.put(1, state="running", tries=1)
        with arc_.store(self.api).lock(key="run-1"):  # its run holds the key: alive
            arc_.tick(self.api)
        self.assertEqual((self.req(1)["state"], self.req(1)["tries"]), ("running", 1))
        arc_.tick(self.api)  # the key is free: the run is gone; queued again and started on the freed slot
        self.assertEqual((self.req(1)["state"], self.req(1)["tries"], self.req(1)["slot"]), ("starting", 2, 2))
        arc_.tick(self.api)  # starting a moment ago: not lost yet
        self.assertEqual(self.req(1)["state"], "starting")
        self.put(1, started="2000-01-01T00:00:00+00:00")
        arc_.tick(self.api)
        one = self.req(1)
        self.assertEqual((one["state"], one["slot"]), ("done", None))
        self.assertIn("the run was lost 3 times", one["error"])
        self.assertIn("slot 2 [ARC Work]: free", self.echo("slots", "status"))

    def test_a_run_started_after_its_request_was_declared_lost_does_nothing(self):
        arc_.request(self.api, "HEAD", ["fake:t1"])
        arc_.execute(self.api, 1)  # queued, not starting: not this run's
        self.assertEqual(self.req(1)["state"], "queued")
        self.assertFalse(self.where.exists())

    def test_one_serve_at_a_time(self):
        with arc_.store(self.api).lock(key="serve"):
            r = self.p.run("arc", "serve")
        self.assertEqual(r.returncode, 1)
        self.assertIn("another one runs", r.stdout)

    # --- the task type ---

    def add_task(self, work: bool = True, **fields) -> int:
        """A released task of type arc, in work as the runner takes it (else open)."""
        f = {"tests": ["fake:t1", "fake:t2"], "commit": "HEAD", "data": {"x": 1}, "callback": ["local", "cb", "go"],
             **fields}
        tid = int(self.echo("tasks", "add", "check it", "--type", "arc",
                            *[a for k, v in f.items() for a in ("--field", f"{k}={json.dumps(v)}")]))
        self.echo("tasks", "release", str(tid))
        if work:
            self.echo("tasks", "move", str(tid), "work")
        return tid

    def task(self, tid: int) -> dict:
        return json.loads(self.echo("tasks", "show", str(tid), "--json"))

    def step(self, name: str, tid: int) -> dict | None:
        out = self.echo("arc", "step", name, input=json.dumps({"task": self.task(tid), "run": {}, "deps": [],
                                                               "message": "", "resume": False, "attempt": 1}))
        return json.loads(out) if name == "prepare" else None

    def done_request(self, n: int, results: dict) -> None:
        self.put(n, state="done", results=results)

    def test_the_task_queues_its_request_waits_for_it_then_its_agent_shows_it(self):
        tid = self.add_task()
        self.assertEqual(self.step("prepare", tid), {"wait": "ARC request 1 queued"})
        self.assertEqual(self.task(tid)["fields"]["request"], 1)
        self.assertFalse(self.req(1)["background"])  # a task's request is a foreground one
        self.put(1, waits="no slot has the tag ARC")
        self.assertEqual(self.step("prepare", tid), {"wait": "ARC request 1 queued: no slot has the tag ARC"})
        self.done_request(1, {"fake:t1": "passed", "fake:t2": "passed"})
        got = self.step("prepare", tid)
        self.assertEqual(got["env"]["ECHO_ARC_REQUEST"], "1")  # arc's command, no model
        self.assertIn("2 passed, 0 failed", got["input"])
        self.assertEqual(len(arc_.numbers(self.api)), 1)

    def test_arc_is_matt_flow_s_arc_unit_and_its_request_is_what_arc_result_reads(self):
        flow = module("matt-flow.flow")
        flow.bind(self.p.api("matt-flow"))
        self.assertEqual(flow.arc_type(), "arc")  # through matt-flow:arc, its one provider
        self.assertEqual(flow.ARC_CALLBACK, ["matt-flow", "arc-result"])
        req = self.req(arc_.request(self.api, self.head, ["fake:t1"]))
        self.assertTrue({"tests", "commit", "results"} <= set(req))  # flow.arc_result reads these

    def test_bad_fields_or_no_commit_block_the_task(self):
        got = self.step("prepare", self.add_task(callback="cb"))
        self.assertIn("needs the fields tests", got["block"])
        got = self.step("prepare", self.add_task(commit="nope"))
        self.assertEqual(got, {"block": "no such commit: nope"})

    def test_a_task_opened_again_after_its_requests_error_queues_a_new_one(self):
        tid = self.add_task()
        self.step("prepare", tid)
        self.put(1, state="done", error="the run was lost 3 times")
        self.assertEqual(self.step("prepare", tid), {"wait": "ARC request 2 queued"})
        self.assertEqual(self.task(tid)["fields"]["request"], 2)

    def blocked_reason(self, tid: int) -> str:
        events = json.loads(self.echo("tasks", "log", str(tid), "--json"))
        return next(e["reason"] for e in reversed(events) if e["event"] == "moved" and e.get("new") == "blocked")

    def test_the_finish_hands_the_results_to_the_callback_and_the_task_is_done(self):
        tid = self.add_task()
        self.step("prepare", tid)
        self.done_request(1, {"fake:t1": "failed", "fake:t2": "passed"})
        self.step("finish", tid)
        t = self.task(tid)
        self.assertEqual(t["status"], "done")
        result = next(s["text"] for s in t["sections"] if s["name"] == "result")
        self.assertIn("1 passed, 1 failed (fake:t1)", result)
        self.assertIn("go {'x': 1} {'fake:t1': 'failed', 'fake:t2': 'passed'}", result)

    def test_a_failed_callback_or_a_requests_error_blocks_the_task(self):
        tid = self.add_task(data={"fail": 3})
        self.step("prepare", tid)
        self.done_request(1, {"fake:t1": "passed", "fake:t2": "passed"})
        self.step("finish", tid)
        self.assertEqual(self.task(tid)["status"], "blocked")
        self.assertIn("the callback local cb failed", self.blocked_reason(tid))
        tid = self.add_task()
        self.step("prepare", tid)
        self.put(2, state="done", error="the run was lost 3 times")
        self.step("finish", tid)
        self.assertEqual(self.task(tid)["status"], "blocked")
        self.assertIn("lost 3 times", self.blocked_reason(tid))

    def test_the_runner_runs_a_done_request_through_its_agent_and_the_finish(self):
        tid = self.add_task(work=False)
        self.step("prepare", tid)
        self.done_request(1, {"fake:t1": "passed", "fake:t2": "passed"})
        self.echo("runner", "start", "--once")
        t = self.task(tid)
        self.assertEqual(t["status"], "done", self.echo("runner", "log"))
        self.assertIn("2 passed, 0 failed", next(s["text"] for s in t["sections"] if s["name"] == "result"))
