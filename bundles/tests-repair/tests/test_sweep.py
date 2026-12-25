"""The test sweep: tests-repair's runner service pins the dev branch's head, lists its tests there through ARC, runs
the stalest of them at that commit through ARC in the background, batch by batch, keeps its state in the clone's store
across stops (every effect outside made once by its key), asks again what a request left at the same commit, and
hands the reds to one released tests-repair task."""
import importlib.util
import json
import types
import unittest
from pathlib import Path
from unittest import mock

from echo import testkit
from echo.testkit import TestCase, module

_SHARED = {}

HEAD = "d" * 40  # the dev branch's head
NEW = "f" * 40  # the dev branch moved ahead
PAST = "2000-01-01T00:00:00+00:00"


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


def process(api):
    """The sweep module as a new process of the service has it: its own repair and flow, bound to API."""
    sweep = fresh("tests-repair.sweep")
    repair = fresh("tests-repair.repair")
    repair.flow = fresh("matt-flow.flow")
    repair.bind(api)
    sweep.repair = repair
    return sweep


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


def opt(args: tuple, name: str):
    return args[args.index(name) + 1] if name in args else None


class SweepTests(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        api = shared_api()
        for name in ("sweep.json", "give-up.json"):
            (api.store("sweep").path / name).unlink(missing_ok=True)
        self.api = Configured(api, sweep=True, sweep_size=300, sweep_pause=0,  # no limits here: LimitTests has them
                              sweep_per_day=0, sweep_tasks_per_day=0)
        self.head = HEAD
        self.rows, self.works, self.made, self.reqs, self.listings = [], [], [], {}, {}
        self.keys, self.task_keys = {}, {}  # ARC's and the tasks store's: key -> the request / (the task, its payload)
        self.gone = set()  # the requests taken (`arc take`): ARC has them no more; self.reqs keeps every one it made
        self.echoed, self.calls = [], []
        self.stop_after = None  # "arc request", "arc take", "tasks add" or "tasks release": the runner stops
        # right after it
        self.stop_before = None  # "tasks release": the runner stops right before it
        self.sweep = self.load()

    def load(self):
        """The sweep module as a new process of the service has it, over stubbed commands."""
        sweep = process(self.api)
        self.flow = f = sweep.repair.flow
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
        if a[:2] == ("arc", "request"):
            key = opt(a, "--key")
            n = self.keys.get(key)
            if n is None or n in self.gone or (self.reqs.get(n) or {}).get("key") != key:  # one request a key
                n = max(self.reqs, default=0) + 1
                self.keys[key] = n
                self.reqs[n] = {"id": n, "key": key, "state": "queued", "commit": opt(a, "--commit"),
                                "tests": ids_of(a), "list": "--list" in a, "background": "--background" in a,
                                "explicit": "--explicit" in a, "budget": opt(a, "--budget"), "results": {},
                                "error": None, "waits": None, "report_version": None, "listed": None}
                if self.stop_after == "arc request":
                    raise Stop()
            return out(json.dumps(self.reqs[n]))
        if a[:2] == ("arc", "show"):
            if a[2] == "--key":  # the request made with the key, never a new one
                n = self.keys.get(a[3])
                req = self.reqs.get(n) if n is not None and (self.reqs.get(n) or {}).get("key") == a[3] else None
            else:
                req = self.reqs.get(int(a[2]))
            req = None if req is None or req["id"] in self.gone else req
            return out(json.dumps(req)) if req else out("", 1, "arc: no such request")
        if a[:2] == ("arc", "rows"):
            n = int(a[2])
            req = self.reqs.get(n)
            if req is None or n in self.gone:
                return out("", 1, "arc: no such request")
            if not req["list"] or req["state"] != "done" or req["error"] or req["listed"] is None:
                return out("", 1, f"arc: request {n} is no finished listing")
            return out(json.dumps(self.listings[n]))
        if a[:2] == ("arc", "take"):  # the answer, then the request is gone with its rows and key
            n = int(a[2])
            req = self.reqs.get(n)
            if req is None or n in self.gone:
                return out("", 1, "arc: no such request")
            if req["state"] != "done":
                return out("", 1, f"arc: request {n} is not finished ({req['state']}): take it once it is done")
            self.gone.add(n)
            self.listings.pop(n, None)
            if self.stop_after == "arc take":
                raise Stop()
            return out(json.dumps(req))
        raise AssertionError(f"unexpected command {a}")

    def tasks(self, *a):
        self.calls.append(a)
        if a[:3] == ("list", "--type", "work"):
            return self.works
        if a[:3] == ("list", "--type", "tests-repair"):
            return self.made
        if a[0] == "add":
            key = opt(a, "--key")
            fields = {}
            for i, x in enumerate(a):
                if x == "--field":
                    k, _, v = a[i + 1].partition("=")
                    fields[k] = json.loads(v)
                if x == "--field-file":
                    k, _, path = a[i + 1].partition("=")
                    fields[k] = json.loads(Path(path).read_text(encoding="utf-8"))
            payload = [a[1], opt(a, "--type"), fields, opt(a, "--body")]
            if key in self.task_keys:  # the tasks store keeps one task a key, made as the add asks
                tid, had = self.task_keys[key]
                if had != payload:
                    raise self.flow.FlowError(f"tasks add: the add key {key} is task {tid}, made as another task")
                return {"id": tid, "new": False}
            task = {"id": 70 + len(self.made), "title": a[1], "type": opt(a, "--type"), "status": "draft",
                    "fields": fields}
            self.made.append(task)
            self.task_keys[key] = (task["id"], payload)
            if self.stop_after == "tasks add":
                raise Stop()
            return {"id": task["id"], "new": True}
        if a[0] == "show":
            return next(t for t in self.made if str(t["id"]) == a[1])
        if a[0] == "release":
            task = next(t for t in self.made if str(t["id"]) == a[1])
            self.assertEqual(self.task_keys[opt(a, "--key")][0], task["id"])  # only the task made with the key
            self.assertEqual(task["status"], "draft")
            if self.stop_before == "tasks release":
                raise Stop()
            task["status"] = "open"
            if self.stop_after == "tasks release":
                raise Stop()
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

    def batch_requests(self) -> list[tuple]:
        return [e for e in self.requests() if "--list" not in e]

    def takes(self) -> list[tuple]:
        return [e for e in self.echoed if e[:2] == ("arc", "take")]

    def finish(self, n: int, **results) -> None:
        """ARC ran request N: these results, with the explicit report's proof."""
        self.reqs[n].update(state="done", results=results, report_version=1)

    def list_done(self, n: int) -> None:
        """ARC ran the listing request N at its commit: the rows the tests have now."""
        self.listings[n] = [dict(r) for r in self.rows]
        self.reqs[n].update(state="done", listed=len(self.rows))

    def fail(self, n: int, error: str) -> None:
        self.reqs[n].update(state="done", error=error)

    def rounds(self, count: int) -> float:
        for _ in range(count):
            wait = self.sweep.round_(self.api)
        return wait

    def begin(self) -> None:
        """A sweep started and listed (its listing is request 1 of a fresh ARC); its first batch not asked yet."""
        self.assertEqual(self.rounds(1), self.sweep.POLL)
        self.list_done(max(self.reqs))
        self.rounds(1)

    def text(self) -> str:
        return self.sweep.text(self.sweep.view(self.api))

    # --- a sweep's tests and batches ---

    def test_a_sweep_lists_its_commit_through_arc_and_takes_the_stalest_never_one_whose_repair_is_under_way(self):
        self.rows = [row("py:a", "2026-12-01T10:00:00"), row("py:b"), row("py:c", "2026-11-01T10:00:00"),
                     row("py:d", "2026-12-10T10:00:00"), row("py:busy"), row("py:queued", "2026-01-01T10:00:00"),
                     row("py:stuck")]
        self.works = [{"id": 9, "status": "work", "fields": {"repair_tests": ["py:busy"]}},
                      {"id": 8, "status": "done", "fields": {"repair_tests": ["py:c"]}}]  # done: not going
        self.made = [{"id": 5, "status": "open", "fields": {"tests": ["py:queued"]}},  # its repair waits: not swept
                     {"id": 4, "status": "done", "fields": {"tests": ["py:a"]}}]
        self.save({"next": 4, "current": None, "skip": ["py:stuck"],  # the last sweep gave it up: not taken now
                   "last": {"id": 3, "commit": "c" * 40, "ended": PAST, "tests": ["py:stuck"], "results": {},
                            "unresolved": {"py:stuck": "given up after 3 tries"}, "gave_up": None, "task": None}})
        self.api.settings["sweep_size"] = 3
        self.assertEqual(self.sweep.round_(self.api), self.sweep.POLL)  # started, its listing asked
        cur = self.state()["current"]
        self.assertEqual((cur["id"], cur["commit"], cur["tests"]), (4, HEAD, None))
        (listing,) = self.requests()
        self.assertEqual(listing, ("arc", "request", "--commit", HEAD, "--list", "--background", "--key",
                                   f"{cur['token']}.list.a0", "--json"))
        self.assertIn("listing its tests", self.text())
        self.list_done(1)
        self.assertEqual(self.sweep.round_(self.api), 0.0)  # read: the tests taken, the batches planned
        self.assertEqual(self.sweep.round_(self.api), self.sweep.POLL)  # the first batch asked
        state = self.state()
        cur = state["current"]
        self.assertEqual(cur["tests"], ["py:b", "py:c", "py:a"])
        self.assertEqual((cur["listing"]["done"], cur["listing"]["spent"]), (True, None))
        self.assertEqual(state["skip"], [])  # left out of this selection only
        self.assertEqual(self.takes(), [("arc", "take", "1")])  # its tests saved: ARC keeps it no more
        self.assertIn(1, self.gone)
        (req,) = self.batch_requests()
        self.assertEqual(req[:4], ("arc", "request", "--commit", HEAD))
        self.assertEqual(ids_of(req), ["py:b", "py:c", "py:a"])
        self.assertIn("--explicit", req)
        self.assertIn("--background", req)  # task requests go first
        self.assertEqual((opt(req, "--budget"), opt(req, "--key")), ("auto", f"{cur['token']}.b0.a0"))
        self.assertEqual(cur["batches"][0]["request"], 2)

    def test_nothing_to_take_spends_no_sweep(self):
        self.begin()
        self.assertEqual(self.sweep.round_(self.api), self.sweep.IDLE)
        state = self.state()
        self.assertEqual((state["current"], state["next"], state["last"]), (None, 1, None))
        self.assertEqual(self.batch_requests(), [])

    def test_batches_hold_whole_groups_about_a_few_minutes_each_with_each_group_s_preparation_once(self):
        rows = [row("py:g1a", group="py:G1", speed="very-slow", median=100.0), row("py:m", speed="medium", median=3.0),
                row("py:g1b", group="py:G1", speed="very-slow", median=100.0),
                row("py:new", speed=None, median=None),  # never measured: very-slow's limit, 150
                row("py:f", "2026-12-01T10:00:00", speed="fast", median=None, seconds=1.0),  # no median: its last
                row("py:x1", group="py:X", setup=90.0), row("py:x2", group="py:X", setup=90.0)]  # setup once: 92
        got = self.sweep.plan(rows, self.sweep.tests_engine.limits_of({}))
        # 200 alone; 3 + 150 + 1 = 154; X's 92 does not fit beside 154 (its 2 s of tests alone would)
        self.assertEqual([b["tests"] for b in got], [["py:g1a", "py:g1b"], ["py:m", "py:new", "py:f"],
                                                     ["py:x1", "py:x2"]])

    def test_one_batch_in_flight_at_a_time_and_its_outcomes_are_kept(self):
        self.rows = [row("py:a", group="py:A", median=100.0), row("py:b", group="py:B", median=100.0)]
        self.begin()
        self.assertEqual(self.rounds(2), self.sweep.POLL)  # asks the first batch, then waits for it
        self.assertEqual(len(self.reqs), 2)
        self.finish(2, **{"py:a": "passed"})
        self.rounds(2)  # reads the first, asks the second
        self.assertEqual([ids_of(r) for r in self.batch_requests()], [["py:a"], ["py:b"]])
        cur = self.state()["current"]
        self.assertEqual(cur["results"], {"py:a": "passed"})
        self.assertEqual([(b["done"], b["request"]) for b in cur["batches"]], [(True, 2), (False, 3)])
        self.assertTrue(all(r["background"] for r in self.reqs.values()))

    # --- stops and ARC's answers ---

    def test_a_restarted_runner_resumes_the_same_sweep_and_reads_a_request_that_finished_meanwhile(self):
        self.rows = [row("py:a", group="py:A", median=100.0), row("py:b", group="py:B", median=100.0)]
        self.rounds(1)
        self.list_done(1)  # while no service ran
        self.head = NEW  # the dev branch moved meanwhile: the sweep keeps its commit
        self.sweep = self.load()  # a new process
        self.rounds(2)
        self.finish(2, **{"py:a": "failed"})  # while no service ran
        self.sweep = self.load()
        self.rounds(2)
        cur = self.state()["current"]
        self.assertEqual((cur["id"], cur["commit"], cur["results"]), (1, HEAD, {"py:a": "failed"}))
        self.assertEqual([(r[3], ids_of(r)) for r in self.requests()],
                         [(HEAD, []), (HEAD, ["py:a"]), (HEAD, ["py:b"])])
        self.assertEqual(list(self.reqs), [1, 2, 3])  # nothing asked twice

    def test_stopped_between_asking_and_saving_the_request_it_gets_that_request_back_by_its_key(self):
        self.rows = [row("py:a")]
        self.stop_after = "arc request"
        with self.assertRaises(Stop):
            self.rounds(1)  # the listing
        self.assertIsNone(self.state()["current"]["listing"]["request"])
        self.stop_after = None
        self.sweep = self.load()
        self.rounds(1)
        self.assertEqual(list(self.reqs), [1])  # asked again with the same key: ARC answers with the one made
        self.list_done(1)
        self.rounds(1)
        self.stop_after = "arc request"
        with self.assertRaises(Stop):
            self.rounds(1)  # the batch
        batch = self.state()["current"]["batches"][0]
        self.assertEqual((batch["asked"], batch["request"]), (opt(self.requests()[-1], "--key"), None))
        self.stop_after = None
        self.sweep = self.load()
        self.rounds(1)
        self.assertEqual(len(self.requests()), 4)
        self.assertEqual(list(self.reqs), [1, 2])  # one run of the batch
        self.assertEqual(self.state()["current"]["batches"][0]["request"], 2)

    def test_a_request_arc_lost_or_whose_number_is_another_s_now_is_asked_again(self):
        self.rows = [row("py:a")]
        self.begin()
        self.rounds(1)
        del self.reqs[2]  # ARC lost it
        self.rounds(2)
        self.assertEqual(list(self.reqs), [1, 2])
        self.assertEqual(self.state()["current"]["batches"][0]["request"], 2)
        self.reqs[2] = {**self.reqs[2], "key": "another", "tests": ["py:z"]}  # ... and gave its number to another
        self.finish(2, **{"py:z": "failed"})
        self.rounds(2)
        self.assertEqual(list(self.reqs), [1, 2, 3])
        self.assertEqual(self.reqs[2]["key"], "another")  # never read as ours
        self.assertEqual(self.reqs[3]["tests"], ["py:a"])
        self.assertEqual(self.state()["current"]["batches"][0]["request"], 3)
        self.assertEqual(self.state()["current"]["results"], {})

    def test_a_request_with_the_batch_s_key_but_other_tests_is_a_conflict_said_never_read(self):
        self.rows = [row("py:a")]
        self.begin()
        self.rounds(1)
        self.reqs[2]["tests"] = ["py:z"]
        self.finish(2, **{"py:z": "failed"})
        with self.assertRaisesRegex(self.sweep.SweepError, "request 2 has the key .* but another tests"):
            self.rounds(1)
        self.assertEqual(self.state()["current"]["results"], {})

    # --- what a request leaves: asked again at the sweep's commit ---

    def test_what_a_request_leaves_is_asked_again_at_the_sweep_s_commit_while_dev_moves_until_given_up(self):
        self.rows = [row("py:a", group="py:G"), row("py:b", group="py:G"), row("py:c", group="py:G")]
        self.sweep.BACKOFF = 0.0  # each retry is due at once
        self.begin()
        self.rounds(1)
        self.head = NEW  # the dev branch moves on: the sweep stays at its commit with work left
        self.finish(2, **{"py:a": "passed", "py:b": "incomplete"})  # b never started, c has no outcome
        self.rounds(2)
        self.fail(3, "the slot was lost")  # an error: nothing it says is taken
        self.rounds(2)
        self.finish(4, **{"py:b": "failed", "py:c": "timeout"})
        self.reqs[4]["report_version"] = None  # run by an ARC without the explicit report's proof: no outcome
        self.sweep.BACKOFF = 60.0
        self.rounds(1)
        self.assertGreater(self.sweep.round_(self.api), 0)  # blocked: its next try waits its backoff
        self.assertEqual(len(self.reqs), 4)
        cur = self.state()["current"]
        retry = cur["batches"][0]["retry"]
        self.assertEqual((cur["id"], cur["results"], cur["batches"][0]["attempt"]), (1, {"py:a": "passed"}, 3))
        proof = "ARC request 4 carries no explicit report proof"
        (stuck,) = self.sweep.view(self.api)["blocked"]
        self.assertEqual((stuck["job"], stuck["tries"], stuck["retry"]), ("b0", 3, retry))
        self.assertIn(proof, stuck["error"])
        text = self.text()
        self.assertIn("1 of 3 tests ran, 0 red, 2 to run so far", text)
        self.assertIn(f"waiting: the next try at {retry}", text)
        self.assertIn(f"batch 0 blocked after 3 tries, next at {retry}: {proof}", text)
        self.assertIn("tests-repair sweep --give-up", text)
        state = self.state()
        state["current"]["batches"][0]["retry"] = PAST  # an outage longer than its tries: still tried, same commit
        self.save(state)
        self.rounds(1)
        self.fail(5, "still down")
        self.rounds(1)
        self.assertIsNone(self.state()["last"])  # never moved to the dev branch's head
        self.assertEqual(self.sweep.ask_give_up(self.api),
                         "sweep #1: 2 test(s) of 1 blocked batch(es) given up at the service's next round (a request "
                         "of theirs in flight is read first)")
        self.rounds(2)  # given up (nothing in flight: its tests left are unresolved at once), then handed over
        self.assertEqual([(r[3], ids_of(r), opt(r, "--key")[-6:]) for r in self.batch_requests()],
                         [(HEAD, ["py:a", "py:b", "py:c"], ".b0.a0"), (HEAD, ["py:b", "py:c"], ".b0.a1"),
                          (HEAD, ["py:b", "py:c"], ".b0.a2"), (HEAD, ["py:b", "py:c"], ".b0.a3")])
        state = self.state()
        last = state["last"]
        self.assertIsNone(state["current"])
        self.assertEqual((last["results"], sorted(last["unresolved"]), last["reds"], last["task"]),
                         ({"py:a": "passed"}, ["py:b", "py:c"], [], None))
        self.assertEqual(self.made, [])
        self.assertIn("1 of 3 tests ran, 0 red, 2 unresolved (given up after 4 tries: still down): no task",
                      self.text())
        self.rounds(1)  # the next sweep, at the dev branch's head now; the unresolved ones are not taken by it
        self.list_done(6)
        self.rounds(1)
        cur = self.state()["current"]
        self.assertEqual((cur["id"], cur["commit"], cur["tests"]), (2, NEW, ["py:a"]))

    def test_a_listing_that_keeps_failing_is_tried_again_until_given_up_and_the_sweep_ends_with_no_test(self):
        self.sweep.BACKOFF = 0.0
        self.rounds(1)
        with self.assertRaisesRegex(self.sweep.SweepError, "nothing is blocked"):
            self.sweep.ask_give_up(self.api)
        for n in (1, 2, 3):
            self.fail(n, "no slot")
            self.rounds(2)  # read, then asked again
        self.assertEqual([opt(r, "--key")[-8:] for r in self.requests()],
                         [".list.a0", ".list.a1", ".list.a2", ".list.a3"])
        self.fail(4, "no slot")
        self.rounds(1)
        text = self.text()
        self.assertIn("listing its tests", text)
        self.assertIn("the listing blocked after 4 tries, next at ", text)
        self.assertEqual(self.sweep.ask_give_up(self.api), "sweep #1: its listing given up at the service's next round "
                                                           "(a request of theirs in flight is read first)")
        self.assertEqual(self.rounds(2), self.sweep.IDLE)
        last = self.state()["last"]
        self.assertEqual((last["id"], last["tests"], last["task"]), (1, [], None))
        text = self.text()
        self.assertIn("last sweep #1", text)
        self.assertIn("its listing given up (given up after 4 tries: no slot): no task", text)
        self.rounds(1)
        self.assertEqual(self.state()["current"]["id"], 2)

    def blocked_batch(self) -> int:
        """The sweep's first batch failed TRIES times (each retry due at once): its number of requests so far."""
        self.sweep.BACKOFF = 0.0
        self.begin()
        self.rounds(1)
        for _ in range(self.sweep.TRIES):
            self.fail(max(self.reqs), "no slot")
            self.rounds(1 if _ == self.sweep.TRIES - 1 else 2)
        self.assertEqual(self.state()["current"]["batches"][0]["attempt"], self.sweep.TRIES)
        return len(self.reqs)

    def test_a_give_up_reads_the_request_in_flight_first_so_its_reds_are_kept_and_nothing_runs_beside_it(self):
        self.rows = [row("py:a", group="py:G", median=100.0), row("py:b", group="py:G", median=100.0),
                     row("py:c", median=100.0)]  # two batches: G, then c
        self.blocked_batch()
        self.rounds(1)  # blocked, still tried: its 4th request is in flight
        fourth = max(self.reqs)
        self.assertIn("1 blocked batch", self.sweep.ask_give_up(self.api))
        self.finish(fourth, **{"py:a": "failed", "py:b": "incomplete"})  # it ends red just before the intent is read
        self.rounds(1)
        cur = self.state()["current"]
        self.assertEqual((cur["results"], list(cur["unresolved"])), ({"py:a": "failed"}, ["py:b"]))
        self.assertIn("given up after 4 tries: ARC request", cur["unresolved"]["py:b"])
        self.assertEqual(len(self.reqs), fourth)  # the next batch was not asked beside it
        self.rounds(1)
        self.assertEqual(ids_of(self.batch_requests()[-1]), ["py:c"])
        self.finish(max(self.reqs), **{"py:c": "passed"})
        self.rounds(2)
        (task,) = self.made
        self.assertEqual(task["fields"]["tests"], ["py:a"])  # the late red handed over
        self.assertEqual(self.state()["last"]["unresolved"], {"py:b": cur["unresolved"]["py:b"]})

    def test_a_given_up_job_asked_before_a_stop_gets_its_request_back_by_key_and_reads_it(self):
        self.rows = [row("py:a")]
        made = self.blocked_batch()
        self.stop_after = "arc request"
        with self.assertRaises(Stop):
            self.rounds(1)  # the 4th asked, the runner stopped before its number was saved
        self.stop_after = None
        self.assertEqual(len(self.reqs), made + 1)
        self.sweep.ask_give_up(self.api)
        self.finish(made + 1, **{"py:a": "passed"})
        self.sweep = self.load()
        self.rounds(1)
        self.assertEqual(len(self.reqs), made + 1)  # found by its key, never asked again
        cur = self.state()["current"]
        self.assertEqual((cur["results"], cur["unresolved"], cur["batches"][0]["request"]),
                         ({"py:a": "passed"}, {}, made + 1))
        self.assertIn(("arc", "show", "--key", opt(self.requests()[-1], "--key")), self.echoed)

    def test_a_test_given_up_is_left_out_of_the_next_selection_only(self):
        self.rows = [row("py:a")]  # a project of one test
        self.blocked_batch()
        self.sweep.ask_give_up(self.api)
        self.assertEqual(self.rounds(2), self.sweep.IDLE)  # given up, handed over: nothing ran
        state = self.state()
        self.assertEqual((list(state["last"]["unresolved"]), state["skip"]), (["py:a"], ["py:a"]))
        self.rounds(1)
        self.list_done(max(self.reqs))
        self.assertEqual(self.rounds(2), self.sweep.IDLE)  # its only test left out: nothing to take
        state = self.state()
        self.assertEqual((state["current"], state["next"], state["skip"]), (None, 2, []))
        self.rounds(1)  # the dev branch's head may have fixed it: the next selection takes it again
        self.list_done(max(self.reqs))
        self.rounds(1)
        self.assertEqual(self.state()["current"]["tests"], ["py:a"])

    def test_a_finished_request_is_taken_from_arc_once_its_outcome_is_saved_also_across_a_stop(self):
        self.rows = [row("py:a"), row("py:b")]
        self.rounds(1)
        self.list_done(1)
        self.rounds(1)  # taken and saved; the request not taken from ARC yet
        self.assertEqual(self.state()["current"]["listing"]["spent"], 1)
        self.assertNotIn(1, self.gone)
        self.sweep = self.load()  # stopped before the take: the next process takes it
        self.stop_after = "arc take"
        with self.assertRaises(Stop):
            self.rounds(1)  # ARC removed it, the runner stopped before saving so
        self.stop_after = None
        self.assertIn(1, self.gone)
        self.assertEqual(self.state()["current"]["listing"]["spent"], 1)
        self.sweep = self.load()
        self.rounds(2)  # taken once more (ARC: no such request, nothing to do), then never again; the batch asked
        self.assertEqual(len(self.takes()), 2)
        self.assertEqual(self.state()["current"]["listing"]["spent"], None)
        self.assertEqual(len(self.batch_requests()), 1)
        n = self.state()["current"]["batches"][0]["request"]
        self.finish(n, **{"py:a": "passed", "py:b": "failed"})
        self.rounds(1)  # read: its outcomes saved with the request to take
        cur = self.state()["current"]
        self.assertEqual((cur["results"], cur["batches"][0]["spent"]), ({"py:a": "passed", "py:b": "failed"}, n))
        self.assertNotIn(n, self.gone)
        self.rounds(1)
        self.assertEqual(self.takes()[-1], ("arc", "take", str(n)))
        self.assertEqual(self.gone, set(self.reqs))  # nothing of the sweep's stays in ARC

    def test_a_listing_an_older_sweep_left_undropped_is_taken(self):
        self.rows = [row("py:a")]
        self.rounds(1)
        self.list_done(1)
        self.rounds(1)
        state = self.state()  # as an older sweep saved it: the rows still to drop, no request to take
        state["current"]["listing"].update(spent=None, dropped=False)
        self.save(state)
        self.rounds(1)
        self.assertEqual(self.takes(), [("arc", "take", "1")])
        self.assertNotIn("dropped", self.state()["current"]["listing"])
        self.assertIn(1, self.gone)

    def test_a_retry_waits_its_backoff_and_sweep_says_why(self):
        self.rows = [row("py:a")]
        self.begin()
        self.rounds(1)
        self.fail(2, "the slot was lost")
        self.rounds(1)
        self.assertGreater(self.sweep.round_(self.api), 0)  # waits for the retry: nothing asked
        self.assertEqual(len(self.reqs), 2)
        batch = self.state()["current"]["batches"][0]
        self.assertEqual((batch["attempt"], batch["request"], batch["errors"]), (1, None, ["the slot was lost"]))
        text = self.text()
        self.assertIn(f"waiting: the next try at {batch['retry']}", text)
        self.assertIn(f"batch 0 failed after 1 tries, next at {batch['retry']}: the slot was lost", text)
        self.assertEqual(self.sweep.view(self.api)["blocked"], [])

    # --- the end of a sweep ---

    def test_the_reds_go_to_one_released_repair_task_and_the_next_sweep_takes_the_dev_head_now(self):
        ids = ["py:f", "py:s", "py:t", "py:m", "py:k", "py:p"]
        self.rows = [row(i, group=f"py:{n}", median=100.0) for n, i in enumerate(ids)]  # one test a batch
        says = {"py:f": "failed", "py:s": "too-slow", "py:t": "timeout", "py:m": "missing", "py:k": "skipped",
                "py:p": "passed"}
        self.begin()
        self.rounds(1)
        for n in range(2, 8):  # never run, so in the order of their ids: one request a batch, each its test's outcome
            (tid,) = self.reqs[n]["tests"]
            self.finish(n, **{tid: says[tid]})
            self.rounds(2)
        self.assertEqual([ids_of(r) for r in self.batch_requests()], [[i] for i in sorted(ids)])
        (task,) = self.made
        self.assertEqual((task["type"], task["status"]), ("tests-repair", "open"))  # released at once
        self.assertEqual(task["fields"]["tests"], ["py:f", "py:s", "py:t"])  # only failed, too-slow, timeout
        self.assertEqual((task["fields"]["commit"], task["fields"]["work_model_tag"]), (HEAD, "high"))
        state = self.state()
        self.assertIsNone(state["current"])
        last = state["last"]
        self.assertEqual((last["task"], last["task_state"], last["reds"]),
                         (task["id"], "open", ["py:f", "py:s", "py:t"]))
        (add,) = [c for c in self.calls if c[0] == "add"]
        self.assertEqual(opt(add, "--key"), last["token"])
        self.assertIn("ran 5 of them", opt(add, "--body"))  # the missing one did not run
        self.assertIn("1 were not in that commit", opt(add, "--body"))
        self.assertEqual([c for c in self.calls if c[0] == "release"],
                         [("release", str(task["id"]), "--key", last["token"])])
        self.head = NEW
        self.rows = [row(i, "2026-12-20T10:00:00", group=f"py:{n}", median=100.0) for n, i in enumerate(ids)] \
            + [row("py:never")]
        self.rows[0]["last"]["at"] = "2026-01-01T00:00:00"  # the stalest, but its repair is waiting: not swept
        self.api.settings["sweep_size"] = 2
        self.rounds(1)
        self.list_done(max(self.reqs))
        self.rounds(1)
        cur = self.state()["current"]
        self.assertEqual((cur["id"], cur["commit"], cur["tests"]), (2, NEW, ["py:never", "py:k"]))

    def test_no_red_no_task_and_missing_is_no_red(self):
        self.rows = [row("py:a"), row("py:b")]
        self.begin()
        self.rounds(1)
        self.finish(2, **{"py:a": "passed", "py:b": "missing"})
        self.rounds(2)
        self.assertEqual(self.made, [])
        self.assertNotIn("add", [c[0] for c in self.calls])
        last = self.state()["last"]
        self.assertEqual((last["task"], last["reds"]), (None, []))
        self.assertIn("1 of 2 tests ran, 0 red, 1 not in the commit: no task", self.text())
        self.head = NEW
        self.rounds(1)
        cur = self.state()["current"]
        self.assertEqual((cur["id"], cur["commit"]), (2, NEW))  # the next sweep, at the dev branch's head now

    def red_sweep(self) -> None:
        """A sweep whose one test failed, its batch read: the next round hands it over."""
        self.rows = [row("py:a")]
        self.begin()
        self.rounds(1)
        self.finish(2, **{"py:a": "failed"})
        self.rounds(1)

    def test_stopped_between_making_and_releasing_the_task_there_is_still_exactly_one(self):
        self.red_sweep()
        self.stop_after = "tasks add"
        with self.assertRaises(Stop):
            self.rounds(1)
        self.stop_after = None
        self.assertIsNone(self.state()["current"]["task"])
        self.sweep = self.load()
        self.rounds(1)
        (task,) = self.made  # added again by the sweep's key, as the same task: the store answers with the one made
        self.assertEqual(task["status"], "open")
        self.assertEqual(len([c for c in self.calls if c[0] == "add"]), 2)
        last = self.state()["last"]
        self.assertEqual((last["task"], last["task_state"]), (task["id"], "open"))
        self.assertEqual(len([c for c in self.calls if c[0] == "release"]), 1)

    def test_stopped_after_the_release_before_it_was_saved_the_status_found_is_said_and_nothing_released_again(self):
        self.red_sweep()
        self.stop_after = "tasks release"
        with self.assertRaises(Stop):
            self.rounds(1)
        self.stop_after = None
        cur = self.state()["current"]
        self.assertEqual((cur["task"], cur["task_state"]), (self.made[0]["id"], None))
        self.made[0]["status"] = "work"  # the runner took it meanwhile
        self.sweep = self.load()
        self.rounds(1)
        self.assertEqual(len([c for c in self.calls if c[0] == "release"]), 1)
        self.assertEqual(self.state()["last"]["task_state"], "work")
        self.assertIn(f"task #{self.made[0]['id']} (work)", self.text())

    def test_a_draft_a_person_dropped_before_its_release_is_left_and_said_so(self):
        self.red_sweep()
        self.stop_before = "tasks release"
        with self.assertRaises(Stop):
            self.rounds(1)
        self.stop_before = None
        self.made[0]["status"] = "dropped"
        self.sweep = self.load()
        self.rounds(1)
        self.assertEqual((len(self.made), self.made[0]["status"]), (1, "dropped"))
        self.assertEqual(len([c for c in self.calls if c[0] == "release"]), 1)  # the one the stop cut
        state = self.state()
        self.assertEqual((state["current"], state["last"]["task_state"]), (None, "dropped"))
        self.assertIn(f"task #{self.made[0]['id']} (dropped)", self.text())

    def test_another_task_under_the_sweep_s_key_is_a_conflict_never_adopted_and_the_sweep_waits(self):
        self.red_sweep()
        token = self.state()["current"]["token"]
        self.task_keys[token] = (99, ["Something else", "tests-repair", {"tests": ["py:z"]}, "other"])
        self.assertEqual(self.sweep.round_(self.api), self.sweep.IDLE)
        cur = self.state()["current"]
        self.assertEqual((cur["task"], cur["ended"]), (None, None))
        self.assertIn("made as another task", cur["task_error"])
        self.assertNotIn("release", [c[0] for c in self.calls])
        self.assertIn("every batch is done: the reds go to a tests-repair task; refused: ", self.text())
        del self.task_keys[token]  # the key is free again: the handover goes on
        self.rounds(1)
        last = self.state()["last"]
        self.assertEqual((last["task"], last["task_state"], last["task_error"]), (self.made[0]["id"], "open", None))

    # --- the service ---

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
        self.assertEqual(len(self.reqs), 1)
        state = self.state()
        self.assertEqual((state["current"]["id"], state["next"]), (1, 2))

    def test_sweep_says_the_commit_what_ran_of_all_reds_so_far_the_request_waited_for_and_the_last_task(self):
        self.rows = [row("py:a", group="py:A", median=100.0), row("py:b", group="py:B", median=100.0)]
        self.begin()
        self.rounds(1)
        self.finish(2, **{"py:a": "failed"})
        self.rounds(2)
        self.reqs[3]["waits"] = "a foreground request goes first"
        text = self.text()
        self.assertIn(f"sweep #1 at {HEAD[:10]} since ", text)
        self.assertIn("1 of 2 tests ran, 1 red (py:a), 1 to run so far", text)
        self.assertIn("waiting: ARC request 3 queued: a foreground request goes first", text)
        self.assertIn("no sweep yet",
                      self.sweep.text({"on": True, "current": None, "waiting": None, "blocked": [], "last": None}))
        self.finish(3, **{"py:b": "passed"})
        self.rounds(2)
        text = self.text()
        self.assertIn(f"last sweep #1 at {HEAD[:10]}", text)
        self.assertIn(f"2 of 2 tests ran, 1 red (py:a): task #{self.made[0]['id']} (open)", text)


    def test_the_pipeline_shows_the_sweep_as_a_dev_card_with_its_progress_and_then_the_last_one(self):
        self.assertEqual(self.sweep.report(self.api), [{"stage": "dev", "items": [
            {"id": "sweep", "title": "test sweep", "state": "starting at the service's next round"}]}])
        self.rows = [row("py:a", group="py:A", median=100.0), row("py:b", group="py:B", median=100.0)]
        self.begin()
        self.rounds(1)
        self.finish(2, **{"py:a": "failed"})
        self.rounds(2)
        seen = len(self.echoed)
        ((rep,),) = [r["items"] for r in self.sweep.report(self.api)]
        self.assertEqual(self.echoed[seen:], [])  # read only: no ARC or other command
        self.assertEqual((rep["title"], rep["state"], rep["progress"]),
                         (f"test sweep at {HEAD[:10]}", "running: ARC request 3", {"done": 1, "total": 2}))
        self.assertEqual(rep["detail"], "1 of 2 tests ran, 1 red (py:a), 1 to run")
        self.finish(3, **{"py:b": "passed"})
        self.rounds(2)
        ((nxt, last),) = [r["items"] for r in self.sweep.report(self.api)]
        self.assertEqual(nxt["state"], "starting at the service's next round")
        self.assertEqual((last["title"], last["state"], last["detail"]),
                         (f"last test sweep at {HEAD[:10]}", f"ended, repair task #{self.made[0]['id']}",
                          "2 of 2 tests ran, 1 red (py:a)"))


    # --- the limits: sweep_pause, sweep_per_day, sweep_tasks_per_day ---

    def sweep_red(self, n: int) -> None:
        """One whole sweep whose one test py:tN is red: listed, its batch run, handed over."""
        self.rows = [row(f"py:t{n}")]
        self.assertEqual(self.sweep.round_(self.api), self.sweep.POLL)
        self.list_done(max(self.reqs))
        self.rounds(2)
        self.finish(max(self.reqs), **{f"py:t{n}": "failed"})

    def test_the_next_sweep_waits_for_the_pause_after_the_last_one_ended(self):
        self.api.settings["sweep_pause"] = 900
        self.sweep_red(1)
        self.rounds(2)  # read, handed over
        self.assertIsNone(self.state()["current"])
        wait = self.sweep.round_(self.api)
        self.assertGreater(wait, 890)
        self.assertLessEqual(wait, 900)
        self.assertIsNone(self.state()["current"])  # no sweep started meanwhile
        self.assertIn("the pause (sweep_pause 900s)", self.text())
        ((nxt, _last),) = [r["items"] for r in self.sweep.report(self.api)]
        self.assertIn("next at ", nxt["state"])

    def test_at_most_sweep_per_day_sweeps_start_in_24_hours(self):
        self.api.settings["sweep_per_day"] = 2
        old = "2026-01-01T00:00:00+00:00"  # long ago: not counted
        recent = self.sweep.iso(self.sweep.now() - self.sweep.timedelta(hours=23))
        self.save({"next": 3, "current": None, "last": None, "started_at": [old, recent]})
        self.rows = [row("py:a")]
        self.assertEqual(self.sweep.round_(self.api), self.sweep.POLL)  # one of two in 24 hours: it starts
        self.assertEqual(self.state()["started_at"], [recent, self.state()["current"]["started"]])  # old dropped
        state = self.state()
        state["current"] = None
        self.save(state)
        wait = self.sweep.round_(self.api)  # two in 24 hours: the next waits for the older to leave the day
        self.assertGreater(wait, 3500)
        self.assertLessEqual(wait, 3600)
        self.assertIsNone(self.state()["current"])
        self.assertIn("2 sweeps in 24 hours (sweep_per_day)", self.text())

    def quota_used(self):
        self.api.settings["sweep_tasks_per_day"] = 1
        self.clock = self.sweep.stamp(PAST)
        self.sweep.now = lambda: self.clock
        self.sweep_red(1)
        self.rounds(2)
        self.assertEqual(len(self.made), 1)
        self.clock += self.sweep.DAY - self.sweep.timedelta(seconds=60)

    def restart(self):
        self.sweep = self.load()
        self.sweep.now = lambda: self.clock

    def test_reds_wait_across_sweeps_and_go_together_when_quota_frees_during_the_pause(self):
        self.quota_used()
        self.api.settings["sweep_pause"] = 40
        self.sweep_red(2)
        self.rounds(2)
        self.assertIsNone(self.state()["current"])
        self.assertEqual(self.rounds(1), 40)
        self.restart()
        self.clock += self.sweep.timedelta(seconds=40)
        self.head = NEW
        self.rows = [row("py:t2"), row("py:t3")]
        self.assertEqual(self.rounds(1), 20)  # on time; it wakes for the quota, sooner than the listing's POLL
        self.assertEqual(self.state()["current"]["commit"], NEW)
        self.list_done(max(self.reqs))
        self.rounds(1)
        self.assertEqual(self.state()["current"]["tests"], ["py:t3"])
        self.rounds(1)
        self.finish(max(self.reqs), **{"py:t3": "timeout"})
        self.rounds(2)
        self.assertEqual(len(self.made), 1)
        self.assertEqual(self.rounds(1), 20)  # quota frees before the next sweep
        due = self.clock + self.sweep.timedelta(seconds=20)
        expected = f"2 red test(s) waiting for repair until {self.sweep.iso(due)}"
        self.assertIn(expected, self.text())
        card, last = self.sweep.report(self.api)[0]["items"]
        self.assertIn(expected, card["state"])
        self.assertIn("queued", last["state"])
        self.clock = due
        self.head = "a" * 40
        self.restart()
        self.rounds(1)
        _, task = self.made
        self.assertEqual(task["status"], "open")
        self.assertEqual(task["fields"], {"tests": ["py:t2", "py:t3"], "commit": HEAD, "work_model_tag": "high"})
        self.assertEqual(self.state()["tasks_at"], [self.sweep.iso(due)])
        self.assertIsNone(self.sweep.view(self.api)["held"])
        self.assertEqual(self.state()["last"]["task"], task["id"])
        self.assertEqual(self.rounds(1), 20)
        self.assertIsNone(self.state()["current"])

    def test_saved_pool_resumes_before_add_and_before_release_without_a_second_quota_charge(self):
        self.quota_used()
        self.sweep_red(2)
        self.rounds(2)
        self.sweep_red(3)
        self.rounds(2)
        self.clock += self.sweep.timedelta(seconds=60)
        with mock.patch.object(self.sweep, "make_task", side_effect=Stop):
            with self.assertRaises(Stop):
                self.rounds(1)
        intent = self.state()["pending"]
        self.assertTrue(intent["sending"])
        self.assertEqual(len(self.made), 1)

        self.restart()
        self.stop_before = "tasks release"
        with self.assertRaises(Stop):
            self.rounds(1)
        _, draft = self.made
        self.assertEqual(draft["status"], "draft")
        self.assertEqual(draft["fields"]["tests"], ["py:t2", "py:t3"])
        self.assertEqual(self.task_keys[intent["token"]][0], draft["id"])
        self.assertEqual(self.state()["pending"]["task"], draft["id"])
        charged = [self.sweep.iso(self.clock)]
        self.assertEqual(self.state()["tasks_at"], charged)

        self.restart()
        self.stop_before = None
        self.clock += self.sweep.timedelta(seconds=10)
        self.rounds(1)
        self.assertEqual(draft["status"], "open")
        self.assertEqual(len(self.made), 2)
        self.assertEqual(self.state()["tasks_at"], charged)
        self.assertIsNone(self.sweep.view(self.api)["held"])

    def test_waiting_reds_survive_stops_after_add_and_release_while_arc_is_busy(self):
        self.quota_used()
        self.sweep_red(2)
        self.rounds(2)
        self.assertEqual(self.rounds(1), self.sweep.POLL)
        current = self.state()["current"]
        self.clock += self.sweep.timedelta(seconds=60)
        for command in ("tasks add", "tasks release"):
            self.stop_after = command
            with self.assertRaises(Stop):
                self.rounds(1)
            self.restart()
        self.stop_after = None
        self.rounds(1)
        self.assertEqual(self.state()["current"], current)
        self.assertEqual(self.rounds(1), self.sweep.POLL)
        self.assertEqual(len(self.state()["tasks_at"]), 1)
        self.assertEqual(len([c for c in self.calls if c[0] == "release"]), 2)  # including the first sweep
        _, task = self.made
        self.assertEqual((task["status"], task["fields"]["tests"]), ("open", ["py:t2"]))
        self.assertIsNone(self.sweep.view(self.api)["held"])

    def test_a_legacy_held_sweep_finishes_and_zero_lifts_the_task_limit(self):
        self.quota_used()
        self.sweep_red(2)
        self.rounds(1)
        state = self.state()
        state["current"].update(reds=["py:t2"], held="1 repair tasks in 24 hours (sweep_tasks_per_day)")
        self.save(state)
        self.restart()
        self.rounds(1)
        self.assertIsNone(self.state()["current"])
        self.assertEqual(self.state()["last"]["reds"], ["py:t2"])
        self.assertEqual(len(self.made), 1)
        self.api.settings["sweep_tasks_per_day"] = 0
        self.restart()
        self.rounds(1)
        _, task = self.made
        self.assertEqual(task["fields"]["tests"], ["py:t2"])
        self.assertEqual(task["status"], "open")
        self.assertEqual(len(self.state()["tasks_at"]), 2)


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

    def test_the_tests_are_listed_at_the_sweep_s_commit_by_an_arc_listing_never_in_the_main_checkout(self):
        p = self.project(units=["tests-repair"], files={"_echo/local/src/listing.py": LISTING, "t.txt": "a b c\n"},
                         local={"requires": {"tests-repair": ">=1", "tests": ">=1"},
                                "commands": {"listing": "listing:adapter"},
                                "contrib": {"tests:adapters": [{"id": "listing",
                                                                "value": {"name": "listing", "command": "listing"}}]},
                                "configure": {"slots": {"count": 1, "tags": {"ARC": [1]}},
                                              "pr": {"dev": "develop"}}})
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
        arc_api, arc_ = p.api("arc"), module("arc.arc")
        started = []
        patcher = mock.patch.object(arc_, "start_run", lambda a, n: started.append(n))
        patcher.start()
        self.addCleanup(patcher.stop)
        api = Configured(p.api("tests-repair"), sweep=True)
        sweep = process(api)
        self.assertEqual(sweep.round_(api), sweep.POLL)  # the sweep pinned dev's head, its listing asked
        cur = sweep.read(api)["current"]
        self.assertEqual(cur["commit"], dev)
        listing = arc_.load(arc_api, 1)
        self.assertEqual((listing["list"], listing["background"], listing["commit"], listing["key"]),
                         (True, True, dev, f"{cur['token']}.list.a0"))
        arc_.tick(arc_api)  # ARC admits it as a run and runs it in its slot
        self.assertEqual(started, [1])
        arc_.execute(arc_api, 1)
        self.assertIsNone(arc_.load(arc_api, 1)["error"])
        self.assertEqual(sweep.round_(api), 0.0)
        self.assertEqual(sweep.read(api)["current"]["tests"], ["listing:a", "listing:d"])  # the commit's own
        self.assertEqual(sweep.round_(api), sweep.POLL)
        batch = arc_.load(arc_api, 2)
        self.assertEqual((batch["commit"], batch["tests"], batch["explicit"], batch["background"], batch["budget"]),
                         (dev, ["listing:a"], True, True, "auto"))
        self.assertIsNone(arc_.load(arc_api, 1))  # taken (`arc take`) once the tests taken were saved: gone
        self.assertFalse(arc_.rows_file(arc_api, 1).exists())  # with its rows
        self.assertEqual(p.git("rev-parse", "HEAD"), main)  # the main checkout untouched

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
        self.assertEqual(json.loads(r.stdout), {"on": False, "current": None, "waiting": None, "blocked": [],
                                                "last": None, "next": None, "held": None})
        r = p.run("tests-repair", "sweep", "--give-up")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("nothing is blocked", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
