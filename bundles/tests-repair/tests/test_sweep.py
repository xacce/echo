"""The test sweep: tests-repair's runner service runs the stalest tests at the dev branch's head through ARC in the
background, batch by batch, keeps its state in the clone's store across stops (every effect outside made once by its
key), tries a batch's unsettled tests again, and hands the reds to one released tests-repair task."""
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
        median: float | None = 1.0, seconds: float | None = None, setup: float = 0.0) -> dict:
    """A `tests list --json` row: last run at AT (None: never ran)."""
    last = {"result": "passed", "commit": "c" * 40, "at": at, "seconds": seconds} if at else None
    return {"id": tid, "file": "tests/t.py", "tags": [], "group": group or tid, "speed": speed, "median": median,
            "setup": setup, "last": last}


def ids_of(args: tuple) -> list[str]:
    return [args[i + 1] for i, x in enumerate(args) if x == "--id"]


class SweepTests(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        api = shared_api()
        (api.store("sweep").path / "sweep.json").unlink(missing_ok=True)
        self.api = Configured(api, sweep=True, sweep_size=300)
        self.head = HEAD
        self.rows, self.works, self.made, self.reqs = [], [], [], {}
        self.keys, self.task_keys = {}, {}  # ARC's and the tasks store's: key -> the request / the task made with it
        self.listed_at, self.echoed, self.calls = [], [], []
        self.stop_after = None  # "arc request" or "tasks add": the runner stops right after it made the thing
        self.sweep = self.load()

    def load(self):
        """The sweep module as a new process of the service has it, over stubbed commands."""
        sweep = fresh("tests-repair.sweep")
        repair = fresh("tests-repair.repair")
        repair.flow = f = fresh("matt-flow.flow")
        repair.bind(self.api)
        sweep.repair = repair
        sweep.listed = self.listed  # the listing in a borrowed slot: CommandTests runs the real one
        f.echo = self.echo
        f.tasks = self.tasks
        f.git = lambda *a, **k: self.head if a[0] == "rev-parse" else ""
        f.chain_base = lambda cwd, b: f"origin/{b}"
        f.dev_branch = lambda: "develop"
        f.root = lambda: Path("main")
        return sweep

    # --- the stubbed commands ---

    def listed(self, api, commit):
        self.listed_at.append(commit)
        return [dict(r) for r in self.rows]

    def echo(self, *a, **k):
        a = list(a)
        if "--ids-file" in a:
            i = a.index("--ids-file")
            ids = [x.strip() for x in Path(a[i + 1]).read_text(encoding="utf-8").splitlines() if x.strip()]
            a = a[:i] + [x for t in ids for x in ("--id", t)] + a[i + 2:]
        a = tuple(a)
        self.echoed.append(a)
        out = lambda text="", rc=0, err="": types.SimpleNamespace(returncode=rc, stdout=text, stderr=err)
        if a[:2] == ("arc", "request"):
            key = a[a.index("--key") + 1]
            n = self.keys.get(key)
            if n is None or (self.reqs.get(n) or {}).get("key") != key:  # ARC keeps one request a key
                n = max(self.reqs, default=0) + 1
                self.keys[key] = n
                self.reqs[n] = {"id": n, "state": "queued", "commit": a[a.index("--commit") + 1], "tests": ids_of(a),
                                "background": "--background" in a, "explicit": "--explicit" in a,
                                "budget": float(a[a.index("--budget") + 1]), "key": key, "results": {},
                                "error": None, "waits": None, "report_version": None}
                if self.stop_after == "arc request":
                    raise Stop()
            return out(json.dumps(self.reqs[n]))
        if a[:2] == ("arc", "show"):
            req = self.reqs.get(int(a[2]))
            return out(json.dumps(req)) if req else out("", 1, f"arc: no such request {a[2]}")
        raise AssertionError(f"unexpected command {a}")

    def tasks(self, *a):
        self.calls.append(a)
        if a[:3] == ("list", "--type", "work"):
            return self.works
        if a[:3] == ("list", "--type", "tests-repair"):
            return self.made
        if a[0] == "add":
            key = a[a.index("--key") + 1]
            if key in self.task_keys:  # the tasks store keeps one task a key
                return {"id": self.task_keys[key], "new": False}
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
            self.task_keys[key] = task["id"]
            if self.stop_after == "tasks add":
                raise Stop()
            return {"id": task["id"], "new": True}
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

    def save(self, state: dict) -> None:
        self.api.store("sweep").write("sweep.json", json.dumps(state))

    def requests(self) -> list[tuple]:
        """The `arc request` calls made (asking again with a key ARC knows is one of them, no new request)."""
        return [e for e in self.echoed if e[:2] == ("arc", "request")]

    def finish(self, n: int, **results) -> None:
        """ARC ran request N: these results, with the explicit report's proof."""
        self.reqs[n].update(state="done", results=results, report_version=1)

    def rounds(self, count: int) -> None:
        for _ in range(count):
            self.sweep.round_(self.api)

    # --- a sweep's tests and batches ---

    def test_a_sweep_takes_the_stalest_tests_at_its_commit_never_one_whose_repair_is_under_way(self):
        self.rows = [row("py:a", "2026-12-01T10:00:00"), row("py:b"), row("py:c", "2026-11-01T10:00:00"),
                     row("py:d", "2026-12-10T10:00:00"), row("py:busy"), row("py:queued", "2026-01-01T10:00:00")]
        self.works = [{"id": 9, "status": "work", "fields": {"repair_tests": ["py:busy"]}},
                      {"id": 8, "status": "done", "fields": {"repair_tests": ["py:c"]}}]  # done: not going
        self.made = [{"id": 5, "status": "open", "fields": {"tests": ["py:queued"]}},  # its repair waits: not swept
                     {"id": 4, "status": "done", "fields": {"tests": ["py:a"]}}]
        self.api.settings["sweep_size"] = 3
        self.assertEqual(self.sweep.round_(self.api), self.sweep.POLL)  # started, its first batch asked
        cur = self.state()["current"]
        self.assertEqual(self.listed_at, [HEAD])  # listed at the sweep's commit
        self.assertEqual((cur["id"], cur["commit"], cur["tests"]), (1, HEAD, ["py:b", "py:c", "py:a"]))
        (req,) = self.requests()
        self.assertEqual(req[:4], ("arc", "request", "--commit", HEAD))
        self.assertEqual(ids_of(req), ["py:b", "py:c", "py:a"])
        self.assertIn("--explicit", req)
        self.assertIn("--background", req)  # task requests go first
        self.assertEqual(req[req.index("--key") + 1], f"{cur['token']}.b0.a0")
        self.assertEqual(req[req.index("--budget") + 1], str(cur["batches"][0]["budget"]))
        self.assertEqual(cur["batches"][0]["request"], 1)

    def test_nothing_to_take_spends_no_sweep(self):
        self.assertEqual(self.sweep.round_(self.api), self.sweep.IDLE)
        state = self.state()
        self.assertEqual((state["current"], state["next"]), (None, 1))
        self.assertEqual(self.requests(), [])

    def test_batches_hold_whole_groups_about_a_few_minutes_each_with_budgets_from_the_tests_bounds_and_setups(self):
        rows = [row("py:g1a", group="py:G1", speed="very-slow", median=100.0), row("py:m", speed="medium", median=3.0),
                row("py:g1b", group="py:G1", speed="very-slow", median=100.0),
                row("py:new", speed=None, median=None),  # never measured: its limit is very-slow's
                row("py:f", "2026-12-01T10:00:00", speed="fast", median=None, seconds=1.0),
                row("py:x1", group="py:X", setup=90.0), row("py:x2", group="py:X", setup=90.0)]  # setup once
        limits = self.sweep.repair.tests_engine.limits_of({})
        got = self.sweep.plan(rows, limits)
        self.assertEqual([b["tests"] for b in got], [["py:g1a", "py:g1b"], ["py:m", "py:new", "py:f"],
                                                     ["py:x1", "py:x2"]])
        # very-slow and new: their own limit (150); medium: the slow limit (15); fast: the medium limit (5); the
        # group X's preparation once, in its packing (2 + 90 does not fit beside 154 s) and in its budget
        self.assertEqual([b["budget"] for b in got], [150 + 150 + 60, 15 + 150 + 5 + 60, 5 + 5 + 90 + 60])

    def test_one_batch_in_flight_at_a_time_and_its_outcomes_are_kept(self):
        self.rows = [row("py:a", group="py:A", median=100.0), row("py:b", group="py:B", median=100.0)]
        self.rounds(3)  # starts, asks the first batch, then waits for it
        self.assertEqual(len(self.reqs), 1)
        self.assertEqual(self.sweep.round_(self.api), self.sweep.POLL)
        self.finish(1, **{"py:a": "passed"})
        self.rounds(2)  # reads the first, asks the second
        self.assertEqual([ids_of(r) for r in self.requests()], [["py:a"], ["py:b"]])
        cur = self.state()["current"]
        self.assertEqual(cur["results"], {"py:a": "passed"})
        self.assertEqual([(b["done"], b["request"]) for b in cur["batches"]], [(True, 1), (False, 2)])
        self.assertTrue(all(r["background"] for r in self.reqs.values()))

    # --- stops and ARC's answers ---

    def test_a_restarted_runner_resumes_the_same_sweep_and_reads_a_request_that_finished_meanwhile(self):
        self.rows = [row("py:a", group="py:A", median=100.0), row("py:b", group="py:B", median=100.0)]
        self.rounds(1)
        self.finish(1, **{"py:a": "failed"})  # while no service ran
        self.head = NEW  # the dev branch moved meanwhile: the sweep keeps its commit
        self.sweep = self.load()  # a new process
        self.rounds(2)
        cur = self.state()["current"]
        self.assertEqual((cur["commit"], cur["results"]), (HEAD, {"py:a": "failed"}))
        self.assertEqual([(r[3], ids_of(r)) for r in self.requests()], [(HEAD, ["py:a"]), (HEAD, ["py:b"])])
        self.assertEqual(self.listed_at, [HEAD])  # listed once

    def test_stopped_between_asking_and_saving_the_request_it_gets_that_request_back_by_its_key(self):
        self.rows = [row("py:a")]
        self.stop_after = "arc request"
        with self.assertRaises(Stop):
            self.rounds(1)
        self.stop_after = None
        self.assertIsNone(self.state()["current"]["batches"][0]["request"])
        self.sweep = self.load()
        self.rounds(1)
        self.assertEqual(len(self.requests()), 2)  # asked again with the same key ...
        self.assertEqual(list(self.reqs), [1])  # ... ARC answers with the request made with it: one run
        self.assertEqual(self.state()["current"]["batches"][0]["request"], 1)

    def test_a_request_arc_lost_or_whose_number_is_another_s_now_is_asked_again(self):
        self.rows = [row("py:a")]
        self.rounds(1)
        self.reqs.clear()  # ARC lost it
        self.rounds(2)
        self.assertEqual(list(self.reqs), [1])
        self.assertEqual(self.state()["current"]["batches"][0]["request"], 1)
        self.reqs[1] = {**self.reqs[1], "key": "another", "tests": ["py:z"]}  # ... and gave its number to another
        self.rounds(2)
        self.assertEqual(list(self.reqs), [1, 2])
        self.assertEqual(self.reqs[1]["key"], "another")  # never read as ours
        self.assertEqual(self.state()["current"]["batches"][0]["request"], 2)
        self.assertEqual(self.state()["current"]["results"], {})

    def test_a_request_with_the_batch_s_key_but_other_tests_is_a_conflict_said_never_read(self):
        self.rows = [row("py:a")]
        self.rounds(1)
        self.reqs[1]["tests"] = ["py:z"]
        self.finish(1, **{"py:z": "failed"})
        with self.assertRaisesRegex(self.sweep.SweepError, "request 1 has the key .* but another tests"):
            self.rounds(1)
        self.assertEqual(self.state()["current"]["results"], {})

    def test_unsettled_tests_are_asked_again_at_the_sweep_s_commit_then_unrun_and_settled_ones_kept(self):
        self.rows = [row("py:a", group="py:G"), row("py:b", group="py:G"), row("py:c", group="py:G")]
        self.sweep.BACKOFF = 0.0  # the retry is due at once
        self.rounds(1)
        self.head = NEW  # the dev branch moves: the retries stay at the sweep's commit
        self.finish(1, **{"py:a": "passed", "py:b": "incomplete"})  # b never started, c has no outcome
        self.rounds(2)
        self.finish(2, **{"py:b": "failed"})
        self.reqs[2]["error"] = "the slot was lost"  # an error: nothing it says is taken
        self.rounds(2)
        self.finish(3, **{"py:b": "failed", "py:c": "timeout"})
        self.reqs[3]["report_version"] = None  # run by an ARC without the explicit report's proof
        self.rounds(2)  # reads it, then the sweep ends
        self.assertEqual([(r[3], ids_of(r), r[r.index("--key") + 1][-6:]) for r in self.requests()],
                         [(HEAD, ["py:a", "py:b", "py:c"], ".b0.a0"), (HEAD, ["py:b", "py:c"], ".b0.a1"),
                          (HEAD, ["py:b", "py:c"], ".b0.a2")])
        last = self.state()["last"]  # TRIES requests: the sweep went on, b and c unrun, no red
        self.assertEqual((last["results"], sorted(last["unrun"]), last["reds"], last["task"]),
                         ({"py:a": "passed"}, ["py:b", "py:c"], [], None))
        self.assertIn("no explicit report proof", last["unrun"]["py:b"])
        self.assertEqual(self.made, [])
        text = self.sweep.text(self.sweep.view(self.api))
        self.assertIn("1/3 tests ran, 0 red, 2 unrun (ARC request 3 carries no explicit report proof", text)

    def test_a_retry_waits_its_backoff_and_sweep_says_why(self):
        self.rows = [row("py:a")]
        self.rounds(1)
        self.reqs[1].update(state="done", error="the slot was lost")
        self.rounds(1)
        self.assertGreater(self.sweep.round_(self.api), 0)  # waits for the retry: nothing asked
        self.assertEqual(len(self.requests()), 1)
        batch = self.state()["current"]["batches"][0]
        self.assertEqual((batch["attempt"], batch["request"], batch["errors"]), (1, None, ["the slot was lost"]))
        text = self.sweep.text(self.sweep.view(self.api))
        self.assertIn(f"waiting: the batch is asked again at {batch['retry']}", text)
        self.assertIn(f"the batch's try 1 of {self.sweep.TRIES} failed: the slot was lost", text)

    # --- the end of a sweep ---

    def test_the_reds_go_to_one_released_repair_task_and_the_next_sweep_takes_the_dev_head_now(self):
        ids = ["py:f", "py:s", "py:t", "py:m", "py:k", "py:p"]
        self.rows = [row(i, group=f"py:{n}", median=100.0) for n, i in enumerate(ids)]  # one test a batch
        self.rounds(1)
        for n, (tid, result) in enumerate(zip(ids, ["failed", "too-slow", "timeout", "missing", "skipped", "passed"]),
                                          1):
            self.finish(n, **{tid: result})
            self.rounds(2)
        (task,) = self.made
        self.assertEqual((task["type"], task["status"]), ("tests-repair", "open"))  # released at once
        self.assertEqual(task["fields"]["tests"], ["py:f", "py:s", "py:t"])  # only failed, too-slow, timeout
        self.assertEqual((task["fields"]["commit"], task["fields"]["work_model_tag"]), (HEAD, "high"))
        state = self.state()
        self.assertIsNone(state["current"])
        last = state["last"]
        self.assertEqual((last["task"], last["task_state"], last["reds"]),
                         (task["id"], "released", ["py:f", "py:s", "py:t"]))
        (add,) = [c for c in self.calls if c[0] == "add"]
        self.assertEqual(add[add.index("--key") + 1], last["token"])
        self.head = NEW
        self.rows = [row(i, "2026-12-20T10:00:00", group=f"py:{n}", median=100.0) for n, i in enumerate(ids)] \
            + [row("py:never")]
        self.rows[0]["last"]["at"] = "2026-01-01T00:00:00"  # the stalest, but its repair is waiting: not swept
        self.api.settings["sweep_size"] = 2
        self.rounds(1)
        cur = self.state()["current"]
        self.assertEqual((cur["id"], cur["commit"], cur["tests"]), (2, NEW, ["py:never", "py:k"]))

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
        (task,) = self.made  # added again by the sweep's key: the tasks store answers with the one made
        self.assertEqual(task["status"], "open")
        self.assertEqual(len([c for c in self.calls if c[0] == "add"]), 2)
        self.assertEqual(self.state()["last"]["task"], task["id"])
        self.assertEqual([c for c in self.calls if c[0] == "release"], [("release", str(task["id"]))])

    def test_a_task_saved_but_not_released_is_released_once_and_one_a_person_dropped_is_left_and_said_so(self):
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
        self.assertEqual((cur["task"], cur["task_state"]), (self.made[0]["id"], None))
        self.made[0]["status"] = "dropped"  # a person dropped the draft meanwhile
        self.sweep = self.load()
        self.rounds(1)
        self.assertEqual((len(self.made), self.made[0]["status"]), (1, "dropped"))
        self.assertNotIn("release", [c[0] for c in self.calls])
        state = self.state()
        self.assertEqual((state["current"], state["last"]["task_state"]), (None, "dropped"))
        self.assertIn(f"task #{self.made[0]['id']} not released (found dropped)",
                      self.sweep.text(self.sweep.view(self.api)))

    # --- the service ---

    def test_off_it_does_nothing(self):
        self.api.settings["sweep"] = False

        def sleep(seconds):
            raise Stop()
        self.sweep.time = types.SimpleNamespace(sleep=sleep)  # the module's own copy: idle forever, here stopped
        with self.assertRaises(Stop):
            self.sweep.serve(self.api)
        self.assertEqual((self.echoed, self.calls, self.listed_at), ([], [], []))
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
        self.assertEqual(len(self.reqs), 1)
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
        self.assertIn("1/2 tests ran, 1 red (py:a) so far", text)
        self.assertIn("waiting: ARC request 2 queued: a foreground request goes first", text)
        self.assertIn("no sweep yet", self.sweep.text({"on": True, "current": None, "waiting": None, "last": None}))
        self.finish(2, **{"py:b": "passed"})
        self.rounds(2)
        text = self.sweep.text(self.sweep.view(self.api))
        self.assertIn(f"last sweep #1 at {HEAD[:10]}", text)
        self.assertIn(f"2/2 tests ran, 1 red (py:a): task #{self.made[0]['id']} released", text)


# A list-only test adapter: the tests named in the listed folder's t.txt.
LISTING = """import json
from pathlib import Path
def adapter(api, argv):
    names = (Path(argv[1]) / "t.txt").read_text(encoding="utf-8").split()
    print(json.dumps([{"id": i, "file": "t.txt"} for i in names]))
    return 0
"""


class CommandTests(TestCase):
    """The commands and the service on a real project."""
    tags = ("cpu-low", "disk-low")

    def test_the_tests_are_listed_at_the_sweep_s_commit_in_a_borrowed_slot_never_the_main_checkout_s(self):
        p = self.project(units=["tests-repair"], files={"_echo/local/src/listing.py": LISTING, "t.txt": "a b c\n"},
                         local={"requires": {"tests-repair": ">=1", "tests": ">=1"},
                                "commands": {"listing": "listing:adapter"},
                                "contrib": {"tests:adapters": [{"id": "listing",
                                                                "value": {"name": "listing", "command": "listing"}}]},
                                "configure": {"slots": {"count": 1, "tags": {"ARC": [1]}}}})
        main = p.git("rev-parse", "HEAD")
        p.git("switch", "-q", "-c", "develop")  # the dev branch: c deleted, d new, b perma red
        p.write("t.txt", "a b d\n")
        r = p.run("tests", "perma", "add", "listing:b", "--why", "failed in a filler")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        p.git("add", "-A")
        p.git("commit", "-q", "-m", "dev moves on")
        dev = p.git("rev-parse", "HEAD")
        p.git("switch", "-q", "main")  # the main checkout lags behind
        r = p.run("slots", "init")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        api, sweep = p.api("tests-repair"), module("tests-repair.sweep")
        slots = sweep.slots_.Slots(api)
        with sweep.contextlib.redirect_stdout(sweep.io.StringIO()):
            sweep.slots_.borrow_reserved(slots, sweep.HOLDER, main, sweep.SLOT_TAG)  # a stopped listing left it
        self.assertEqual([r["id"] for r in sweep.listed(api, dev)], ["listing:a", "listing:d"])
        self.assertEqual([r["id"] for r in sweep.listed(api, main)], ["listing:a", "listing:b", "listing:c"])
        self.assertIsNone(slots.holder(1))  # given back each time
        self.assertEqual(p.git("rev-parse", "HEAD"), main)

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
