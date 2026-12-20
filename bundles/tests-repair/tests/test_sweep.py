"""The test sweep: tests-repair's runner service runs the stalest tests through ARC in the background, batch by batch
at the dev branch's head, keeps its state in the clone's store across stops, and hands the reds to one released
tests-repair task."""
import importlib.util
import json
import types
import unittest
from pathlib import Path

from echo import testkit
from echo.testkit import TestCase, module

_SHARED = {}

HEAD = "d" * 40  # the dev branch's head
NEW = "f" * 40  # the dev branch moved ahead


def shared_api():
    """tests-repair's api on one project the module's tests share (each test starts with no sweep state)."""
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


class Configured:
    """The real api with these tests-repair settings."""

    def __init__(self, api, **settings):
        self._api, self.settings = api, {**api.settings, **settings}

    def __getattr__(self, name):
        return getattr(self._api, name)


class Stop(BaseException):
    """The runner stopped right here (the process is gone: nothing after it ran)."""


def row(tid: str, at: str | None = None, group: str | None = None, speed: str | None = "fast",
        median: float | None = 1.0, seconds: float | None = None) -> dict:
    """A `tests list --json` row: last run at AT (None: never ran)."""
    last = {"result": "passed", "commit": "c" * 40, "at": at, "seconds": seconds} if at else None
    return {"id": tid, "file": "tests/t.py", "tags": [], "group": group or tid, "speed": speed, "median": median,
            "last": last}


class SweepTests(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        api = shared_api()
        (api.store("sweep").path / "sweep.json").unlink(missing_ok=True)
        self.api = Configured(api, sweep=True, sweep_size=300)
        self.head = HEAD
        self.rows, self.works, self.made, self.reqs = [], [], [], {}
        self.echoed, self.calls = [], []
        self.stop_after = None  # "arc request" or "tasks add": the runner stops right after it
        self.sweep = self.load()

    def load(self):
        """The sweep module as a new process of the service has it, over stubbed commands."""
        sweep = fresh("tests-repair.sweep")
        repair = fresh("tests-repair.repair")
        repair.flow = f = fresh("matt-flow.flow")
        repair.bind(self.api)
        sweep.repair = repair
        f.echo = self.echo
        f.tasks = self.tasks
        f.git = lambda *a, **k: self.head if a[0] == "rev-parse" else ""
        f.chain_base = lambda cwd, b: f"origin/{b}"
        f.dev_branch = lambda: "develop"
        f.root = lambda: Path("main")
        return sweep

    # --- the stubbed commands ---

    def echo(self, *a, **k):
        a = list(a)
        if "--ids-file" in a:
            i = a.index("--ids-file")
            ids = [x.strip() for x in Path(a[i + 1]).read_text(encoding="utf-8").splitlines() if x.strip()]
            a = a[:i] + [x for t in ids for x in ("--id", t)] + a[i + 2:]
        a = tuple(a)
        self.echoed.append(a)
        out = lambda text="", rc=0, err="": types.SimpleNamespace(returncode=rc, stdout=text, stderr=err)
        if a[:3] == ("tests", "list", "--json"):
            self.assertEqual(k["env"], {"ECHO_TESTS_NOT": ""})  # every speed
            return out(json.dumps(self.rows))
        if a[:2] == ("arc", "request"):
            n = max(self.reqs, default=0) + 1
            self.reqs[n] = {"id": n, "state": "queued", "commit": a[a.index("--commit") + 1],
                            "tests": [a[i + 1] for i, x in enumerate(a) if x == "--id"],
                            "background": "--background" in a, "explicit": "--explicit" in a,
                            "budget": float(a[a.index("--budget") + 1]), "made": self.sweep.now(), "results": {},
                            "error": None, "waits": None}
            if self.stop_after == "arc request":
                raise Stop()
            return out(json.dumps(self.reqs[n]))
        if a[:2] == ("arc", "show"):
            req = self.reqs.get(int(a[2]))
            return out(json.dumps(req)) if req else out("", 1, "arc: no such request")
        if a[:2] == ("arc", "list"):
            return out(json.dumps([self.reqs[n] for n in sorted(self.reqs, reverse=True)]))
        raise AssertionError(f"unexpected command {a}")

    def tasks(self, *a):
        self.calls.append(a)
        if a[:3] == ("list", "--type", "work"):
            return self.works
        if a[:3] == ("list", "--type", "tests-repair"):
            return self.made
        if a[0] == "add":
            fields = {}
            for i, x in enumerate(a):
                if x == "--field":
                    k, _, v = a[i + 1].partition("=")
                    fields[k] = json.loads(v)
                if x == "--field-file":
                    k, _, path = a[i + 1].partition("=")
                    fields[k] = json.loads(Path(path).read_text(encoding="utf-8"))
            task = {"id": 70 + len(self.made), "title": a[1], "type": a[a.index("--type") + 1], "status": "draft",
                    "fields": fields}
            self.made.append(task)
            if self.stop_after == "tasks add":
                raise Stop()
            return {"id": task["id"]}
        if a[0] == "show":
            return next(t for t in self.made if str(t["id"]) == a[1])
        if a[0] == "release":
            task = next(t for t in self.made if str(t["id"]) == a[1])
            self.assertEqual(task["status"], "draft")
            task["status"] = "open"
            return None
        raise AssertionError(f"unexpected tasks command {a}")

    # --- helpers ---

    def state(self) -> dict:
        return json.loads((self.api.store("sweep").path / "sweep.json").read_text(encoding="utf-8"))

    def requests(self) -> list[tuple]:
        return [e for e in self.echoed if e[:2] == ("arc", "request")]

    def finish(self, n: int, **results) -> None:
        """ARC ran request N: these results."""
        self.reqs[n].update(state="done", results=results)

    def rounds(self, count: int) -> None:
        for _ in range(count):
            self.sweep.round_(self.api)

    # --- the sweep ---

    def test_a_sweep_takes_the_stalest_tests_at_the_dev_head_never_one_a_work_task_was_given(self):
        self.rows = [row("py:a", "2026-12-01T10:00:00"), row("py:b"), row("py:c", "2026-11-01T10:00:00"),
                     row("py:d", "2026-12-10T10:00:00"), row("py:busy")]
        self.works = [{"id": 9, "status": "work", "fields": {"repair_tests": ["py:busy"]}},
                      {"id": 8, "status": "done", "fields": {"repair_tests": ["py:c"]}}]  # done: not going
        self.api.settings["sweep_size"] = 3
        self.assertEqual(self.sweep.round_(self.api), self.sweep.POLL)  # started, its first batch asked
        cur = self.state()["current"]
        self.assertEqual((cur["id"], cur["commit"], cur["tests"]), (1, HEAD, ["py:b", "py:c", "py:a"]))
        (req,) = self.requests()
        self.assertEqual(req[:4], ("arc", "request", "--commit", HEAD))
        self.assertEqual([req[i + 1] for i, x in enumerate(req) if x == "--id"], ["py:b", "py:c", "py:a"])
        self.assertIn("--explicit", req)
        self.assertIn("--background", req)  # task requests go first
        self.assertEqual(cur["batches"][0]["request"], 1)

    def test_batches_hold_whole_groups_about_a_few_minutes_each_with_budgets_from_the_tests_bounds(self):
        rows = [row("py:g1a", group="py:G1", speed="very-slow", median=100.0), row("py:m", speed="medium", median=3.0),
                row("py:g1b", group="py:G1", speed="very-slow", median=100.0),
                row("py:new", speed=None, median=None),  # never measured: its limit is very-slow's
                row("py:f", "2026-12-01T10:00:00", speed="fast", median=None, seconds=1.0)]
        limits = self.sweep.tests_engine.limits_of({})
        got = self.sweep.plan(rows, limits)
        self.assertEqual([b["tests"] for b in got], [["py:g1a", "py:g1b"], ["py:m", "py:new", "py:f"]])
        # very-slow and new: their own limit (150); medium: the slow limit (15); fast: the medium limit (5)
        self.assertEqual([b["budget"] for b in got], [150 + 150 + 60, 15 + 150 + 5 + 60])

    def test_one_batch_in_flight_at_a_time_and_its_outcomes_are_kept(self):
        self.rows = [row("py:a", group="py:A", median=100.0), row("py:b", group="py:B", median=100.0)]
        self.rounds(3)  # starts, asks the first batch, then waits for it
        self.assertEqual(len(self.requests()), 1)
        self.assertEqual(self.sweep.round_(self.api), self.sweep.POLL)
        self.finish(1, **{"py:a": "passed"})
        self.rounds(2)  # reads the first, asks the second
        self.assertEqual([r[5] for r in self.requests()], ["py:a", "py:b"])
        cur = self.state()["current"]
        self.assertEqual(cur["results"], {"py:a": "passed"})
        self.assertEqual([(b["done"], b["request"]) for b in cur["batches"]], [(True, 1), (False, 2)])
        self.assertTrue(all(r["background"] for r in self.reqs.values()))

    def test_a_restarted_runner_resumes_the_same_sweep_and_reads_a_request_that_finished_meanwhile(self):
        self.rows = [row("py:a", group="py:A", median=100.0), row("py:b", group="py:B", median=100.0)]
        self.rounds(1)
        self.finish(1, **{"py:a": "failed"})  # while no service ran
        self.head = NEW  # the dev branch moved meanwhile: the sweep keeps its commit
        self.sweep = self.load()  # a new process
        self.rounds(2)
        cur = self.state()["current"]
        self.assertEqual((cur["commit"], cur["results"]), (HEAD, {"py:a": "failed"}))
        self.assertEqual([(r[3], r[5]) for r in self.requests()], [(HEAD, "py:a"), (HEAD, "py:b")])  # a not again

    def test_stopped_between_asking_and_saving_the_request_it_takes_that_request_never_a_second_run(self):
        self.rows = [row("py:a")]
        self.stop_after = "arc request"
        with self.assertRaises(Stop):
            self.rounds(1)
        self.stop_after = None
        self.assertIsNone(self.state()["current"]["batches"][0]["request"])
        self.sweep = self.load()
        self.rounds(1)
        self.assertEqual(len(self.requests()), 1)
        self.assertEqual(self.state()["current"]["batches"][0]["request"], 1)

    def test_an_older_request_for_the_same_tests_is_not_taken_and_one_never_made_is_asked_once(self):
        self.reqs[1] = {"id": 1, "state": "done", "commit": HEAD, "tests": ["py:a"], "background": True,
                        "made": "2026-01-01T00:00:00+00:00", "results": {"py:a": "passed"}, "error": None}
        self.rows = [row("py:a")]
        self.rounds(1)
        batch = self.state()["current"]["batches"][0]
        state = self.state()
        state["current"]["batches"][0]["request"] = None  # stopped after the intent, before `arc request` ran
        self.api.store("sweep").write("sweep.json", json.dumps(state))
        self.reqs.pop(batch["request"])
        self.sweep = self.load()
        self.rounds(1)
        self.assertEqual(len(self.requests()), 2)  # the first attempt (gone) and this one; request 1 not taken
        self.assertEqual(self.state()["current"]["batches"][0]["request"], 2)

    def test_a_request_arc_lost_is_asked_again(self):
        self.rows = [row("py:a")]
        self.rounds(1)
        self.reqs.clear()
        self.rounds(2)
        self.assertEqual(len(self.requests()), 2)

    def test_the_reds_go_to_one_released_repair_task_and_the_next_sweep_takes_the_dev_head_now(self):
        ids = ["py:f", "py:s", "py:t", "py:m", "py:k", "py:i", "py:u", "py:p", "py:e"]
        self.rows = [row(i, group=f"py:{n}", median=100.0) for n, i in enumerate(ids)]  # one test a batch
        self.rounds(1)
        outcomes = ["failed", "too-slow", "timeout", "missing", "skipped", "incomplete", "unknown", "passed"]
        for n, (tid, result) in enumerate(zip(ids, outcomes), 1):
            self.finish(n, **{tid: result})
            self.rounds(2)
        self.reqs[9].update(state="done", error="the run was lost 3 times")  # the last batch: no outcome
        self.rounds(2)  # reads it, then hands the reds over
        (task,) = self.made
        self.assertEqual((task["type"], task["status"]), ("tests-repair", "open"))  # released at once
        self.assertEqual(task["fields"]["tests"], ["py:f", "py:s", "py:t"])  # only failed, too-slow, timeout
        self.assertEqual((task["fields"]["commit"], task["fields"]["work_model_tag"]), (HEAD, "high"))
        state = self.state()
        self.assertIsNone(state["current"])
        last = state["last"]
        self.assertEqual((last["task"], last["released"], last["reds"]), (task["id"], True, ["py:f", "py:s", "py:t"]))
        self.assertEqual(task["fields"]["sweep"], last["token"])
        self.assertEqual(last["batches"][-1]["error"], "the run was lost 3 times")
        self.head = NEW
        self.rows = [row(i, "2026-12-20T10:00:00", group=f"py:{n}", median=100.0) for n, i in enumerate(ids)] \
            + [row("py:never")]
        self.api.settings["sweep_size"] = 2
        self.rounds(1)
        cur = self.state()["current"]
        self.assertEqual((cur["id"], cur["commit"], cur["tests"]), (2, NEW, ["py:never", "py:e"]))

    def test_no_red_no_task(self):
        self.rows = [row("py:a"), row("py:b")]
        self.rounds(1)
        self.finish(1, **{"py:a": "passed", "py:b": "missing"})  # missing is no red
        self.rounds(2)
        self.assertEqual(self.made, [])
        self.assertNotIn("add", [c[0] for c in self.calls])
        self.assertEqual(self.state()["last"]["task"], None)
        self.head = NEW
        self.rounds(1)
        cur = self.state()["current"]
        self.assertEqual((cur["id"], cur["commit"]), (2, NEW))  # the next sweep, at the dev branch's head now

    def test_stopped_between_making_and_releasing_the_task_there_is_still_exactly_one(self):
        self.rows = [row("py:a")]
        self.rounds(1)
        self.finish(1, **{"py:a": "failed"})
        self.stop_after = "tasks add"
        with self.assertRaises(Stop):
            self.rounds(2)
        self.stop_after = None
        self.assertIsNone(self.state()["current"]["task"])
        self.sweep = self.load()
        self.rounds(1)
        (task,) = self.made  # found by the sweep's token, not made again
        self.assertEqual(task["status"], "open")
        self.assertEqual(self.state()["last"]["task"], task["id"])
        self.assertEqual([c for c in self.calls if c[0] == "release"], [("release", str(task["id"]))])

    def test_a_task_saved_but_not_released_is_released_once_and_one_a_person_moved_is_left(self):
        self.rows = [row("py:a")]
        self.rounds(1)
        self.finish(1, **{"py:a": "failed"})
        real = self.tasks

        def stop_at_release(*a):
            if a[0] == "release":
                raise Stop()
            return real(*a)
        self.sweep.repair.flow.tasks = stop_at_release
        with self.assertRaises(Stop):
            self.rounds(2)
        cur = self.state()["current"]
        self.assertEqual((cur["task"], cur["released"]), (self.made[0]["id"], False))
        self.made[0]["status"] = "dropped"  # a person dropped the draft meanwhile
        self.sweep = self.load()
        self.rounds(1)
        self.assertEqual(len(self.made), 1)
        self.assertEqual(self.made[0]["status"], "dropped")
        self.assertIsNone(self.state()["current"])

    def test_off_it_does_nothing(self):
        self.api.settings["sweep"] = False
        def sleep(seconds):
            raise Stop()
        self.sweep.time = types.SimpleNamespace(sleep=sleep)  # the module's own copy: idle forever, here stopped
        with self.assertRaises(Stop):
            self.sweep.serve(self.api)
        self.assertEqual((self.echoed, self.calls), ([], []))
        self.assertFalse((self.api.store("sweep").path / "sweep.json").exists())

    def test_two_services_at_once_run_one_sweep_the_second_ends(self):
        self.rows = [row("py:a")]
        first, second = self.sweep, self.load()  # two processes of the service on one clone
        real, ended = first.round_, []

        def round_(api):
            real(api)
            ended.append(second.serve(self.api))  # the second starts while the first runs its sweep
            raise Stop()
        first.round_ = round_
        with self.assertRaises(Stop):
            first.serve(self.api)
        self.assertEqual(ended, [1])
        self.assertEqual(len(self.requests()), 1)
        state = self.state()
        self.assertEqual((state["current"]["id"], state["next"]), (1, 2))

    def test_sweep_says_the_commit_done_of_all_reds_so_far_the_request_waited_for_and_the_last_task(self):
        self.rows = [row("py:a", group="py:A", median=100.0), row("py:b", group="py:B", median=100.0)]
        self.rounds(1)
        self.finish(1, **{"py:a": "failed"})
        self.rounds(2)
        self.reqs[2]["waits"] = "a foreground request goes first"
        text = self.sweep.text(self.sweep.view(self.api))
        self.assertIn(f"sweep #1 at {HEAD[:10]}", text)
        self.assertIn("1/2 tests ran, 1 red so far (py:a)", text)
        self.assertIn("waiting: ARC request 2 queued: a foreground request goes first", text)
        self.assertIn("no sweep yet", self.sweep.text({"on": True, "current": None, "waiting": None, "last": None}))
        self.finish(2, **{"py:b": "passed"})
        self.rounds(2)
        text = self.sweep.text(self.sweep.view(self.api))
        self.assertIn(f"last sweep #1 at {HEAD[:10]}", text)
        self.assertIn(f"2 tests, 1 red: task #{self.made[0]['id']}", text)


# A list-only test adapter: the tests a, b and c in t.txt.
LISTING = """import json
def adapter(api, argv):
    print(json.dumps([{"id": i, "file": "t.txt"} for i in ("a", "b", "c")]))
    return 0
"""


class CommandTests(TestCase):
    """The commands and the service on a real project."""
    tags = ("cpu-low", "disk-low")

    def test_the_sweep_takes_what_tests_list_gives_never_a_perma_red_one(self):
        p = self.project(units=["tests-repair"], files={"_echo/local/src/listing.py": LISTING, "t.txt": "a b c\n"},
                         local={"requires": {"tests-repair": ">=1", "tests": ">=1"},
                                "commands": {"listing": "listing:adapter"},
                                "contrib": {"tests:adapters": [{"id": "listing",
                                                                "value": {"name": "listing", "command": "listing"}}]}})
        r = p.run("tests", "perma", "add", "listing:b", "--why", "failed in a filler")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        sweep, repair = fresh("tests-repair.sweep"), fresh("tests-repair.repair")
        sweep.repair, repair.flow = repair, fresh("matt-flow.flow")
        repair.flow.echo = lambda *a, cwd=None, env=None, check=True: p.run(*a, env=env)  # the real `tests list`
        repair.flow.tasks = lambda *a: []  # no work task going
        self.assertEqual([r["id"] for r in sweep.stalest(300)], ["listing:a", "listing:c"])

    def test_the_service_is_contributed_and_sweep_says_it_is_off_by_default(self):
        p = self.project(units=["tests-repair"], local={"requires": {"tests-repair": ">=1"}})
        r = p.run("explain", "runner:services")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("tests-repair:sweep", r.stdout)
        r = p.run("tests-repair", "sweep")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("the sweep is off", r.stdout)
        self.assertIn("no sweep yet", r.stdout)
        r = p.run("tests-repair", "sweep", "--json")
        self.assertEqual(json.loads(r.stdout), {"on": False, "current": None, "waiting": None, "last": None})


if __name__ == "__main__":
    unittest.main()
