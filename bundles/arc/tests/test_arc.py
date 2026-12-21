"""arc: the queue in the clone's store, serve's tick on the slots tagged ARC, a run of the tests unit in the borrowed
slot's worktree and its results, a lost run, and the task type arc through its steps and through the runner."""
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from echo.testkit import stand_registry, TestCase, module

arc_ = module("arc.arc")

# The project's stand-in adapter (tests:adapters): tests are lines `ID` in *.fake files; FAKE_FAIL fails ids.
FAKE = """import json, os, subprocess
from pathlib import Path


def fake(api, argv):
    import time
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
    skip = os.environ.get("FAKE_SKIP", "").split(",")
    ids = Path(argv[2]).read_text().split()
    if os.environ.get("FAKE_SLEEP"):
        time.sleep(float(os.environ["FAKE_SLEEP"]))
    Path(argv[3]).write_text(json.dumps({i: {"result": "failed" if i in fail else "skipped" if i in skip else "passed",
                                             "seconds": 0.1} for i in ids}))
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
                                                   "runner": {"poll_seconds": 0.2},
                                                   "arc": {"explicit_budget": 2}}})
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

    def slot_holder(self, n: int) -> Path:
        return arc_.slots_.Slots(self.api).slot(n).holder

    def run_and_spy(self, n: int):
        """Execute request N with the fake adapter's FAKE_WHERE and return the api.run calls it made."""
        calls = []
        real = self.api.run

        def spy(unit, command, args, **kw):
            calls.append((unit, command, list(args)))
            return real(unit, command, args, **kw)
        with mock.patch.dict(os.environ, {"FAKE_WHERE": str(self.where)}), \
                mock.patch.object(self.api, "run", spy):
            arc_.execute(self.api, n)
        return calls

    def configure_slots(self, numbers: list[int], count: int = 3) -> None:
        """The project's slots setting rewritten: COUNT slots, NUMBERS carrying the tag ARC."""
        doc = self.p.local_doc()
        doc["configure"] = {**doc.get("configure", {}), "slots": {"count": count, "tags": {"ARC": numbers}}}
        self.p.write("_echo/local/unit.json", json.dumps(doc, indent=1))
        self.p.git("add", "-A")
        self.p.git("commit", "-q", "-m", "slots")
        self.head = self.p.git("rev-parse", "HEAD")
        self.api = self.p.api("arc")  # a fresh api: settings are cached per runtime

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

    def test_a_large_request_takes_its_ids_from_a_file(self):
        names = [f"long-{i:03d}-" + "x" * 50 for i in range(300)]
        ids = self.p.tmp / "ids.txt"
        ids.write_text("".join("fake:" + n + "\n" for n in names), encoding="utf-8")
        got = json.loads(self.echo("arc", "request", "--commit", self.head, "--ids-file", str(ids), "--json"))
        self.assertEqual((len(got["tests"]), got["explicit"]), (300, False))
        self.assertEqual(got["tests"][0], "fake:" + names[0])

    def test_an_explicit_request_runs_fresh_and_reports_a_skip_as_skipped_not_passed(self):
        self.init_slots()
        self.echo("tests", "run", "--id", "fake:t1", "--id", "fake:t2")  # cached as passed on this code
        arc_.request(self.api, self.head, ["fake:t1", "fake:t2"], explicit=True)
        arc_.tick(self.api)
        env = dict(os.environ, FAKE_WHERE=str(self.where), FAKE_SKIP="t2")
        with mock.patch.object(os, "environ", env):
            arc_.execute(self.api, 1)
        one = self.req(1)
        self.assertIsNone(one["error"], one["error"])
        self.assertEqual(one["results"], {"fake:t1": "passed", "fake:t2": "skipped"})
        self.assertEqual(one["report_version"], arc_.EXPLICIT_REPORT)  # the executor's proof

    def test_explicit_results_never_assume_a_pass_from_silence(self):
        report = self.p.tmp / "report.json"
        report.write_text(json.dumps({"fake:t1": {"result": "passed"}, "fake:t2": {"result": "weird"},
                                      "fake:t3": {"result": "missing"},
                                      "fake:t4": {"result": "missing", "listed": False},
                                      "fake:t5": {"result": "timeout", "started": False},
                                      "fake:t6": {"result": "timeout", "started": True}}), encoding="utf-8")
        got = arc_.explicit_results(["fake:t1", "fake:t2", "fake:t3", "fake:t4", "fake:t5", "fake:t6", "fake:t7"], 1,
                                    "", report)
        self.assertEqual(got, {"fake:t1": "passed", "fake:t2": "unknown", "fake:t3": "incomplete",
                               "fake:t4": "missing", "fake:t5": "incomplete", "fake:t6": "timeout",
                               "fake:t7": "unknown"})
        self.assertEqual(arc_.explicit_results(["fake:t6"], 3, "over budget", report), {"fake:t6": "timeout"})
        plain = self.p.tmp / "plain.json"
        plain.write_text(json.dumps({"fake:t1": {"result": "passed"}}), encoding="utf-8")
        with self.assertRaisesRegex(arc_.ArcError, "without a timeout result"):
            arc_.explicit_results(["fake:t1"], 3, "over budget", plain)  # exit 3 needs a timeout report
        with self.assertRaisesRegex(arc_.ArcError, "exited 2"):
            arc_.explicit_results(["fake:t1"], 2, "tests: broke", report)  # unexpected exit: never a verdict
        with self.assertRaisesRegex(arc_.ArcError, "wrote no report"):
            arc_.explicit_results(["fake:t1"], 1, "tests: broke", self.p.tmp / "missing.json")

    def test_an_explicit_request_with_a_hanging_adapter_times_out_bounded(self):
        self.init_slots()
        arc_.request(self.api, self.head, ["fake:t1"], explicit=True)
        arc_.tick(self.api)
        env = dict(os.environ, FAKE_WHERE=str(self.where), FAKE_SLEEP="30", FAKE_NO_LOAD="1")
        with mock.patch.object(os, "environ", env):
            arc_.execute(self.api, 1)
        one = self.req(1)
        self.assertIsNone(one["error"], one["error"])
        self.assertEqual(one["results"], {"fake:t1": "timeout"})
        self.assertEqual(one["report_version"], arc_.EXPLICIT_REPORT)

    def test_an_explicit_request_runs_with_its_own_budget_else_the_setting(self):
        self.init_slots()
        arc_.request(self.api, self.head, ["fake:t1"], explicit=True, background=True, budget=42.5)
        self.assertEqual(self.req(1)["budget"], 42.5)
        arc_.tick(self.api)
        calls = self.run_and_spy(1)
        args = next(a for u, c, a in calls if (u, c) == ("tests", "run"))
        self.assertEqual(args[args.index("--budget") + 1], "42.5")
        self.assertEqual(self.req(1)["results"], {"fake:t1": "passed"})
        arc_.request(self.api, self.head, ["fake:t2"], explicit=True)
        self.assertIsNone(self.req(2)["budget"])
        arc_.tick(self.api)
        calls = self.run_and_spy(2)
        args = next(a for u, c, a in calls if (u, c) == ("tests", "run"))
        self.assertEqual(args[args.index("--budget") + 1], "2")  # the setting explicit_budget
        self.assertEqual(json.loads(self.echo("arc", "request", "--commit", self.head, "--id", "fake:t3",
                                              "--explicit", "--budget", "90", "--json"))["budget"], 90.0)

    def test_a_budget_is_refused_without_explicit_or_when_not_over_zero(self):
        with self.assertRaisesRegex(arc_.ArcError, "explicit request"):
            arc_.request(self.api, self.head, ["fake:t1"], budget=10)
        for bad in (0, -1, True, "10", float("inf"), float("nan")):
            with self.assertRaisesRegex(arc_.ArcError, "finite number of seconds over 0"):
                arc_.request(self.api, self.head, ["fake:t1"], explicit=True, budget=bad)
        self.assertEqual(arc_.numbers(self.api), [])

    def test_a_budgeted_request_is_in_v3_so_a_dispatcher_before_the_budget_never_runs_it(self):
        """An older dispatcher reads top-level and v2/ records and would run a budgeted one under explicit_budget:
        it sees only a done reservation. This one reads v3/, a foreground budgeted request going first."""
        self.init_slots()
        root = arc_.store(self.api).path
        self.assertEqual(arc_.request(self.api, self.head, ["fake:t1"], background=True), 1)  # unbudgeted: v2
        self.assertEqual(arc_.request(self.api, self.head, ["fake:t2"], explicit=True, budget=30), 2)
        self.assertEqual(arc_.request(self.api, self.head, ["fake:t3"], explicit=True, background=True, budget=9), 3)
        self.assertTrue((root / "v2" / "1.json").is_file())
        for n in (2, 3):
            self.assertTrue((root / "v3" / f"{n}.json").is_file())
            marker = json.loads((root / f"{n}.json").read_text(encoding="utf-8"))
            self.assertEqual((marker["state"], marker["queue"]), ("done", "v3"))
            self.assertFalse((root / "v2" / f"{n}.json").exists())
        self.assertEqual([self.req(n)["state"] for n in (1, 2, 3)], ["queued"] * 3)
        self.assertEqual(arc_.numbers(self.api), [1, 2, 3])
        self.assertTrue(arc_.new_foreground(self.api, 1))  # request 2 is a foreground one, though in v3
        self.assertFalse(arc_.new_foreground(self.api, 2))
        arc_.tick(self.api)
        self.assertEqual(self.started, [2])  # the foreground one first, on the one ARC slot
        self.assertEqual([self.req(n)["state"] for n in (1, 2, 3)], ["queued", "starting", "queued"])

    def test_a_key_gives_the_one_request_made_with_it(self):
        n = arc_.request(self.api, self.head, ["fake:t1", "fake:t2"], explicit=True, background=True, budget=20,
                         key="sweep-1.b0.a0")
        self.assertEqual(self.req(n)["key"], "sweep-1.b0.a0")
        again = arc_.request(self.api, "HEAD", ["fake:t1", "fake:t2"], explicit=True, background=True, budget=20.0,
                             key="sweep-1.b0.a0")  # a retry: the same request, nothing queued
        self.assertEqual((again, arc_.numbers(self.api)), (n, [n]))
        with self.assertRaisesRegex(arc_.ArcError, f"the key sweep-1.b0.a0 is request {n}, with another tests, budget"):
            arc_.request(self.api, self.head, ["fake:t1"], explicit=True, background=True, budget=5,
                         key="sweep-1.b0.a0")
        for bad in ("", "-x", "a b", "a/b", "x" * 121):
            with self.assertRaisesRegex(arc_.ArcError, "a request key is"):
                arc_.request(self.api, self.head, ["fake:t1"], key=bad)
        self.assertEqual(arc_.numbers(self.api), [n])
        out = json.loads(self.echo("arc", "request", "--commit", self.head, "--id", "fake:t1", "--id", "fake:t2",
                                   "--explicit", "--background", "--budget", "20", "--key", "sweep-1.b0.a0", "--json"))
        self.assertEqual(out["id"], n)
        self.assertEqual(json.loads(self.echo("arc", "show", "--key", "sweep-1.b0.a0"))["id"], n)
        r = self.p.run("arc", "show", "--key", "sweep-1.b0.a1")  # never made: shown none, none made
        self.assertEqual(r.returncode, 1)
        self.assertIn("no such request", r.stdout + r.stderr)
        self.assertEqual(arc_.numbers(self.api), [n])

    def test_a_key_whose_request_is_gone_makes_a_new_one_and_a_number_is_never_given_again(self):
        root = arc_.store(self.api).path
        n = arc_.request(self.api, self.head, ["fake:t1"], key="k1")
        (root / f"{n}.json").unlink()  # ARC lost it: its number stays given
        m = arc_.request(self.api, self.head, ["fake:t2"])
        self.assertEqual(m, n + 1)
        self.assertIsNone(self.req(n))
        k = arc_.request(self.api, self.head, ["fake:t1"], key="k1")  # the key's entry names a request gone
        self.assertEqual(k, m + 1)
        self.assertEqual((self.req(k)["key"], self.req(m)["key"]), ("k1", None))
        self.assertEqual(arc_.request(self.api, self.head, ["fake:t1"], key="k1"), k)

    def test_keys_are_kept_by_their_digest_so_case_or_a_device_name_never_merges_or_breaks_them(self):
        """Windows folds case and refuses names like CON or a trailing dot: a key's file is its sha256, the exact
        key compared, so Foo and foo are two requests and every key has a file."""
        keys = ["Sweep.b0", "sweep.b0", "x.", "CON", "con"]
        made = [arc_.request(self.api, self.head, [f"fake:t{i + 1}"], key=k) for i, k in enumerate(keys)]
        self.assertEqual(made, [1, 2, 3, 4, 5])
        again = [arc_.request(self.api, self.head, [f"fake:t{i + 1}"], key=k) for i, k in enumerate(keys)]
        self.assertEqual((again, arc_.numbers(self.api)), (made, made))
        names = sorted(p.name for p in (arc_.store(self.api).path / arc_.KEYS).iterdir())
        self.assertEqual(len(names), 5)
        self.assertTrue(all(len(n) == 69 and n.endswith(".json") for n in names), names)
        with self.assertRaisesRegex(arc_.ArcError, "the key sweep.b0 is request 2, with another tests"):
            arc_.request(self.api, self.head, ["fake:t1"], key="sweep.b0")

    def test_the_budget_auto_is_the_run_s_own_sizing(self):
        self.init_slots()
        n = arc_.request(self.api, self.head, ["fake:t1"], explicit=True, background=True, budget="auto")
        self.assertEqual(self.req(n)["budget"], "auto")
        self.assertTrue((arc_.store(self.api).path / arc_.BUDGETED / f"{n}.json").is_file())
        arc_.tick(self.api)
        calls = self.run_and_spy(n)
        args = next(a for u, c, a in calls if (u, c) == ("tests", "run"))
        self.assertEqual(args[args.index("--budget") + 1], "auto")
        self.assertEqual(self.req(n)["results"], {"fake:t1": "passed"})
        old = SimpleNamespace(unit=SimpleNamespace(contract=3))
        with mock.patch.object(self.api, "of", return_value=old):
            with self.assertRaisesRegex(arc_.ArcError, "tests unit api 4"):
                arc_.request(self.api, self.head, ["fake:t1"], explicit=True, budget="auto")
            with self.assertRaisesRegex(arc_.ArcError, "tests unit api 4"):
                arc_.request(self.api, self.head, [], listing=True)
        self.assertEqual(arc_.numbers(self.api), [n])

    def test_a_listing_request_lists_its_commit_s_tests_in_an_arc_slot(self):
        """The tests a commit has, learned through ARC's slots and admission: a test added since is not there."""
        self.init_slots()
        at = self.head
        self.p.write("a.fake", "t1\nt2\nt3\nt4\n")
        self.p.git("add", "-A")
        self.p.git("commit", "-q", "-m", "t4")
        for bad in ({"tests": ["fake:t1"]}, {"explicit": True}):
            with self.assertRaisesRegex(arc_.ArcError, "a listing request"):
                arc_.request(self.api, at, bad.get("tests", []), explicit=bad.get("explicit", False), listing=True)
        n = arc_.request(self.api, at, [], listing=True, background=True, key="sweep-1.list.a0")
        self.assertEqual(arc_.request(self.api, at, [], listing=True, background=True, key="sweep-1.list.a0"), n)
        self.assertTrue((arc_.store(self.api).path / arc_.BUDGETED / f"{n}.json").is_file())  # old dispatchers: no
        arc_.tick(self.api)
        self.assertEqual(self.started, [n])
        calls = self.run_and_spy(n)
        self.assertEqual([(u, c) for u, c, _ in calls], [("tests", "list")])
        req, rows = self.req(n), arc_.rows(self.api, n)
        self.assertEqual((req["state"], req["error"], req["listed"]), ("done", None, len(rows)))
        self.assertEqual(sorted(r["id"] for r in rows if r["id"].startswith("fake:")),
                         ["fake:t1", "fake:t2", "fake:t3"])
        self.assertIn(f"{len(rows)} tests listed", arc_.summary(req))
        self.assertIn("slot 2 [ARC Work]: free", self.echo("slots", "status"))
        ordinary = arc_.request(self.api, at, ["fake:t1"])
        with self.assertRaisesRegex(arc_.ArcError, f"request {ordinary} is no finished listing"):
            arc_.rows(self.api, ordinary)
        with self.assertRaisesRegex(arc_.ArcError, f"request {ordinary} is no finished listing"):
            arc_.drop_rows(self.api, ordinary)
        self.assertEqual(json.loads(self.echo("arc", "rows", str(n), "--drop")), {"id": n, "dropped": True})
        self.assertFalse(arc_.rows_file(self.api, n).exists())  # taken by its caller: not kept on disk
        self.assertTrue(self.req(n)["dropped"])
        with self.assertRaisesRegex(arc_.ArcError, f"request {n}: its rows were dropped"):
            arc_.rows(self.api, n)
        arc_.drop_rows(self.api, n)  # again, after a stop: nothing more

    def test_a_queued_v3_request_says_so_while_no_dispatcher_of_api_5_serves(self):
        """An older dispatcher holding serve never starts a v3 request: show says why it waits."""
        budgeted = arc_.request(self.api, self.head, ["fake:t1"], explicit=True, budget="auto")
        plain = arc_.request(self.api, self.head, ["fake:t2"], background=True)
        record = arc_.store(self.api).path / arc_.DISPATCHER
        self.assertEqual(arc_.shown(self.api, self.req(budgeted))["waits"], arc_.OLD)  # no serve.json: none of api 5
        self.assertIsNone(arc_.shown(self.api, self.req(plain))["waits"])  # v2: an older one runs it
        beat = arc_.now()
        record.write_text(json.dumps({"pid": 1, "api": 4, "beat": beat}), encoding="utf-8")
        self.assertEqual(arc_.shown(self.api, self.req(budgeted))["waits"], arc_.OLD)
        record.write_text(json.dumps({"pid": 1, "api": arc_.API, "beat": "2000-01-01T00:00:00+00:00"}),
                          encoding="utf-8")
        self.assertEqual(arc_.shown(self.api, self.req(budgeted))["waits"], arc_.OLD)  # stopped long ago
        record.write_text(json.dumps({"pid": 1, "api": arc_.API, "beat": beat}), encoding="utf-8")
        self.assertIsNone(arc_.shown(self.api, self.req(budgeted))["waits"])
        self.assertIsNone(self.req(budgeted)["waits"])  # said, never stored
        self.put(budgeted, waits="all slots of the tag ARC are taken")  # said by the api 5 dispatcher then
        self.assertEqual(arc_.shown(self.api, self.req(budgeted))["waits"], "all slots of the tag ARC are taken")
        record.write_text(json.dumps({"pid": 1, "api": arc_.API, "beat": "2000-01-01T00:00:00+00:00"}),
                          encoding="utf-8")  # it stopped; an older one serves now and stamps nothing
        self.assertEqual(arc_.shown(self.api, self.req(budgeted))["waits"], arc_.OLD)

    def test_an_explicit_request_is_refused_on_an_older_tests_unit(self):
        old = SimpleNamespace(unit=SimpleNamespace(contract=2))
        with mock.patch.object(self.api, "of", return_value=old):
            with self.assertRaisesRegex(arc_.ArcError, "tests unit api 3"):
                arc_.request(self.api, self.head, ["fake:t1"], explicit=True)
        self.assertEqual(arc_.numbers(self.api), [])

    def test_a_legacy_request_without_tests_api_uses_the_old_id_invocation(self):
        self.init_slots()
        arc_.request(self.api, self.head, ["fake:t1"])
        arc_.tick(self.api)
        with arc_.changing(self.api, 1) as r:
            r.pop("tests_api", None)  # a request queued by the previous ARC version
        seen, orig = [], self.api.run

        def run(*a, **k):
            seen.append(a)
            return orig(*a, **k)
        env = dict(os.environ, FAKE_WHERE=str(self.where))
        with mock.patch.object(self.api, "run", run), mock.patch.object(os, "environ", env):
            arc_.execute(self.api, 1)
        argv = seen[0][2]
        self.assertIn("--id", argv)
        self.assertNotIn("--ids-file", argv)
        self.assertEqual(self.req(1)["results"], {"fake:t1": "passed"})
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

    def test_a_request_stored_without_background_is_foreground_in_tick_and_execute(self):
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1"], background=True)
        arc_.request(self.api, "HEAD", ["fake:t2"])
        path = arc_.store(self.api).path / "2.json"
        stored = json.loads(path.read_text(encoding="utf-8"))
        stored.pop("background")
        path.write_text(json.dumps(stored), encoding="utf-8")
        arc_.tick(self.api)
        self.assertEqual(self.started, [2])  # the stored old-style request is foreground and passes 1
        self.assertEqual((self.req(1)["state"], self.req(2)["state"]), ("queued", "starting"))
        calls = self.run_and_spy(2)
        self.assertEqual([(c[0], c[1]) for c in calls], [("tests", "run")])
        self.assertNotIn("--parallel", calls[0][2])  # not capped as a background run
        self.assertIn("--ids-file", calls[0][2])
        self.assertIsNone(self.req(2)["error"])
        self.assertEqual(self.req(2)["results"], {"fake:t2": "passed"})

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

    def test_a_foreground_request_queued_between_background_starts_keeps_the_next_one_back(self):
        self.configure_slots([2, 3])
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1"], background=True)
        arc_.request(self.api, "HEAD", ["fake:t2"], background=True)

        def start(api, n):
            self.started.append(n)
            if n == 1:  # another task queues its request as the first background run starts
                arc_.request(api, "HEAD", ["fake:t3"])
        with mock.patch.object(arc_, "start_run", start):
            arc_.tick(self.api)
        self.assertEqual(self.started, [1])  # 2 did not start while foreground 3 was queued
        self.assertEqual((self.req(1)["state"], self.req(3)["state"]), ("starting", "queued"))
        self.assertEqual((self.req(2)["state"], self.req(2)["waits"]), ("queued", arc_.FIRST))
        arc_.tick(self.api)  # next round the foreground request goes first
        self.assertEqual(self.started, [1, 3])
        self.assertEqual(self.req(2)["state"], "queued")

    def test_a_foreground_request_queued_during_a_background_borrow_gives_the_slot_back(self):
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1"], background=True)
        real = arc_.borrow_reserved

        def borrow_reserved(api, n, commit, reservation=None):
            path, reservation = real(api, n, commit, reservation)
            if n == 1:
                arc_.request(api, "HEAD", ["fake:t2"])
            return path, reservation
        with mock.patch.object(arc_, "borrow_reserved", borrow_reserved):
            arc_.tick(self.api)
        self.assertEqual(self.started, [])
        self.assertEqual((self.req(1)["state"], self.req(1)["waits"]), ("queued", arc_.FIRST))
        self.assertIn("slot 2 [ARC Work]: free", self.echo("slots", "status"))
        arc_.tick(self.api)
        self.assertEqual(self.started, [2])  # the foreground one takes the slot; the background one waits
        self.assertEqual(self.req(1)["state"], "queued")

    def test_a_waiting_foreground_request_keeps_a_background_one_from_a_slot_it_could_take(self):
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1"])
        arc_.request(self.api, "HEAD", ["fake:t2"], background=True)
        calls = []

        def borrow_reserved(api, n, commit, reservation=None):
            calls.append(n)
            if n == 1:
                raise arc_.ArcError("no free slot for the test")
            return self.p.tmp / "would-have-worked", "id"
        with mock.patch.object(arc_, "borrow_reserved", borrow_reserved):
            arc_.tick(self.api)
        self.assertEqual(calls, [1])  # the background borrow, which would have succeeded, was not tried
        self.assertEqual(self.started, [])
        self.assertEqual(self.req(1)["waits"], "no free slot for the test")
        self.assertEqual(self.req(2)["waits"], arc_.FIRST)

    def test_background_waits_for_a_foreground_one_only_while_one_is_queued(self):
        self.init_slots()
        for tid in ("fake:t1", "fake:t2", "fake:t3"):
            arc_.request(self.api, "HEAD", [tid], background=True)
        arc_.request(self.api, "HEAD", ["fake:t4"])
        real = arc_.borrow_reserved

        def borrow_reserved(api, n, commit, reservation=None):
            if n == 4:
                raise arc_.ArcError("all slots of the tag ARC are taken")
            return real(api, n, commit, reservation)
        with mock.patch.object(arc_, "borrow_reserved", borrow_reserved):
            arc_.tick(self.api)
        self.assertEqual([self.req(n)["waits"] for n in (1, 2, 3)], [arc_.FIRST] * 3)
        arc_.tick(self.api)  # foreground starts; the oldest background fails to borrow: the rest do not still say FIRST
        self.assertEqual(self.req(4)["state"], "starting")
        self.assertIn("all slots of the tag ARC are taken", self.req(1)["waits"])
        self.assertEqual([self.req(n)["waits"] for n in (2, 3)], [None, None])

    def test_a_manual_tick_does_not_run_beside_a_serve(self):
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1"])
        with arc_.store(self.api).lock(key=arc_.SERVE):
            r = self.p.run("arc", "tick")
        self.assertEqual(r.returncode, 1)
        self.assertIn("another arc serve or tick runs", r.stdout + r.stderr)
        self.assertEqual((self.req(1)["state"], self.started), ("queued", []))

    def test_a_background_request_is_queued_during_a_manual_tick(self):
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1"], background=True)

        def start(api, n):
            self.started.append(n)
            if n == 1:
                arc_.request(api, "HEAD", ["fake:t2"], background=True)
        with mock.patch.object(arc_, "start_run", start):
            arc_.tick(self.api)
        self.assertEqual((self.started, self.req(2)["state"], self.req(2)["background"]),
                         ([1], "queued", True))

    def test_a_background_request_is_in_v2_so_older_dispatchers_cannot_start_it(self):
        root = arc_.store(self.api).path
        self.assertEqual(arc_.request(self.api, "HEAD", ["fake:t1"], background=True), 1)
        self.assertTrue((root / "v2" / "1.json").is_file())
        marker = json.loads((root / "1.json").read_text(encoding="utf-8"))
        self.assertEqual((marker["state"], marker["queue"], marker["background"]), ("done", "v2", True))
        self.assertIn("newer ARC", marker["error"])
        top = lambda: [json.loads(p.read_text(encoding="utf-8")) for p in sorted(root.glob("*.json"))  # noqa: E731
                       if p.stem.isdigit()]
        self.assertEqual([r["id"] for r in top() if r["state"] == "queued"], [])  # an older dispatcher has none
        self.assertEqual(max(r["id"] for r in top()) + 1, 2)  # and its next id counts the reservation
        self.assertEqual(arc_.request(self.api, "HEAD", ["fake:t2"]), 2)
        self.assertEqual([r["id"] for r in top() if r["state"] == "queued"], [2])  # only the foreground one

    def failed_claim(self, target: str) -> None:
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1"], background=True)
        real = {"borrow_reserved": arc_.borrow_reserved, "load": arc_.load, "save": arc_.save}
        armed = {"on": False}

        def borrow_reserved(api, n, commit, reservation=None):
            path, reservation = real["borrow_reserved"](api, n, commit, reservation)
            armed["on"] = True
            return path, reservation

        def flaky(api, *args, **kw):
            if armed["on"]:
                armed["on"] = False
                raise OSError(f"{target} failed")
            return real[target](api, *args, **kw)
        with mock.patch.multiple(arc_, borrow_reserved=borrow_reserved, **{target: flaky}):
            with self.assertRaises(OSError):
                arc_.tick(self.api)
        self.assertEqual((self.started, self.req(1)["state"]), ([], "queued"))
        self.assertIn("slot 2 [ARC Work]: free", self.echo("slots", "status"))
        arc_.tick(self.api)
        self.assertEqual((self.started, self.req(1)["state"], self.req(1)["slot"]), ([1], "starting", 2))

    def test_a_failed_read_gives_the_borrowed_slot_back_for_a_retry(self):
        self.failed_claim("load")

    def test_a_failed_save_gives_the_borrowed_slot_back_for_a_retry(self):
        self.failed_claim("save")

    def test_a_submission_cannot_slip_between_the_identity_scans(self):
        self.configure_slots([2, 3])
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1"], background=True)
        real = arc_.last_id
        calls = []
        in_scan, release = threading.Event(), threading.Event()

        def last_id(api):
            calls.append(1)
            if len(calls) == 2:  # the snapshot's high-water mark (the first: the index built from the history)
                in_scan.set()
                release.wait(5)
            return real(api)

        def produce():
            started_producing.set()
            produced.extend([arc_.request(self.api, "HEAD", ["fake:t2"]),
                             arc_.request(self.api, "HEAD", ["fake:t3"], background=True)])
        produced, started_producing = [], threading.Event()
        with mock.patch.object(arc_, "last_id", last_id):
            worker = threading.Thread(target=arc_.tick, args=(self.api,))
            worker.start()
            self.assertTrue(in_scan.wait(5))
            producer = threading.Thread(target=produce)
            producer.start()
            self.assertTrue(started_producing.wait(5))
            producer.join(0.2)
            self.assertTrue(producer.is_alive())  # waits for the snapshot scan's enqueue lock
            release.set()
            worker.join(5)
            producer.join(5)
        self.assertEqual(produced, [2, 3])
        arc_.tick(self.api)
        self.assertEqual(sorted(self.started), [1, 2])  # foreground 2 is never passed by background 3
        self.assertEqual(self.req(3)["state"], "queued")
        self.finish(2)
        arc_.tick(self.api)
        self.assertLess(self.started.index(2), self.started.index(3))
        self.assertEqual(sorted(self.started), [1, 2, 3])

    def test_a_replaced_holder_is_never_released_by_a_failed_background_claim(self):
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1"], background=True)
        real = arc_.borrow_reserved
        holder = self.slot_holder(2)

        def borrow_reserved(api, n, commit, reservation=None):
            path, reservation = real(api, n, commit, reservation)
            if n == 1:
                info = json.loads(holder.read_text(encoding="utf-8"))
                info.update(id="b" * 32, task="someone-else")
                holder.write_text(json.dumps(info), encoding="utf-8")
                arc_.request(api, "HEAD", ["fake:t2"])  # a foreground arrival rolls the background claim back
            return path, reservation
        with mock.patch.object(arc_, "borrow_reserved", borrow_reserved):
            arc_.tick(self.api)
        self.assertEqual(self.started, [])
        info = json.loads(holder.read_text(encoding="utf-8"))
        self.assertEqual((info["id"], info["task"]), ("b" * 32, "someone-else"))
        self.assertIsNone(self.req(1)["cleanup"])  # the slot is another holder's now, not ours to retry

    def test_an_unreadable_holder_keeps_its_cleanup_before_borrowing_again(self):
        self.configure_slots([2, 3])
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1"], background=True)
        real = {"borrow_reserved": arc_.borrow_reserved, "save": arc_.save}
        armed = {"on": False}
        holder = self.slot_holder(2)
        original = {}

        def borrow_reserved(api, n, commit, reservation=None):
            path, reservation = real["borrow_reserved"](api, n, commit, reservation)
            if n == 1:
                original.update(json.loads(holder.read_text(encoding="utf-8")))
                holder.write_text("{broken", encoding="utf-8")
                armed["on"] = True
            return path, reservation

        def save(api, req):
            if armed["on"]:
                armed["on"] = False
                raise OSError("save failed")
            return real["save"](api, req)
        with mock.patch.multiple(arc_, borrow_reserved=borrow_reserved, save=save):
            with self.assertRaises(OSError):
                arc_.tick(self.api)
        req = self.req(1)
        self.assertEqual((req["state"], req["cleanup"]), ("queued", {"slot": 2, "reservation": original["id"]}))
        arc_.tick(self.api)  # still unreadable: do not borrow slot 3 while this cleanup is pending
        self.assertEqual(self.started, [])
        self.assertIsNone(arc_.slots_.Slots(self.api).slot(3).read())
        self.assertEqual(self.req(1)["cleanup"], {"slot": 2, "reservation": original["id"]})
        holder.write_text(json.dumps(original), encoding="utf-8")  # readable again and still ours
        arc_.tick(self.api)
        self.assertEqual((self.started, self.req(1)["state"], self.req(1)["slot"], self.req(1)["cleanup"]),
                         ([1], "starting", 2, None))

    def test_a_dispatcher_stopped_during_the_checkout_leaves_a_slot_its_next_claim_gives_back_and_no_other(self):
        self.configure_slots([2, 3])
        self.init_slots()
        other = {"id": "c" * 32, "task": "arc-1", "branch": "", "base": "HEAD", "time": arc_.now()}
        self.assertTrue(arc_.slots_.Slots(self.api).slot(3).claim(other))  # another reservation, even of the same name
        arc_.request(self.api, "HEAD", ["fake:t1"], background=True)

        class Stop(BaseException):
            pass

        def borrow_reserved(api, n, commit, reservation=None):
            info = {"id": reservation, "task": f"arc-{n}", "branch": "", "base": commit, "time": arc_.now()}
            self.assertTrue(arc_.slots_.Slots(api).slot(2).claim(info))  # the slot is held, its checkout under way
            raise Stop()
        with mock.patch.object(arc_, "borrow_reserved", borrow_reserved):
            with self.assertRaises(Stop):
                arc_.tick(self.api)
        req = self.req(1)
        self.assertEqual((req["state"], req["reservation"]), ("queued", None))
        self.assertEqual(json.loads(self.slot_holder(2).read_text(encoding="utf-8"))["id"], req["claiming"])
        arc_.tick(self.api)  # restarted: the held slot is given back, then borrowed again under the same id
        req = self.req(1)
        self.assertEqual((self.started, req["state"], req["slot"], req["claiming"]), ([1], "starting", 2, None))
        self.assertEqual(json.loads(self.slot_holder(2).read_text(encoding="utf-8"))["id"], req["reservation"])
        self.assertEqual(json.loads(self.slot_holder(3).read_text(encoding="utf-8")), other)  # never touched

    def test_completion_and_lost_recovery_check_the_requests_reservation_id(self):
        self.init_slots()
        arc_.request(self.api, "HEAD", ["fake:t1"])
        arc_.tick(self.api)
        holder = self.slot_holder(2)
        other = {"id": "b" * 32, "task": "someone-else", "branch": "", "base": "HEAD", "time": "2020-01-01T00:00:00+00:00"}
        holder.write_text(json.dumps(other), encoding="utf-8")
        self.run_and_spy(1)
        self.assertIsNone(self.req(1)["error"])
        self.assertEqual(json.loads(holder.read_text(encoding="utf-8"))["id"], "b" * 32)  # never released another's
        # lost recovery of a second request bound to the same slot id A while B now holds it
        arc_.request(self.api, "HEAD", ["fake:t2"])
        self.put(2, state="starting", slot=2, reservation="a" * 32, started="2000-01-01T00:00:00+00:00")
        arc_.tick(self.api)
        self.assertEqual(json.loads(holder.read_text(encoding="utf-8"))["id"], "b" * 32)
        self.assertEqual(self.req(2)["tries"], 1)

    def test_a_background_run_borrows_no_parallel_slots_and_a_foreground_one_may(self):
        self.init_slots()
        seen = []
        for background, ids in ((True, ["fake:t1"]), (False, ["fake:t2"])):
            n = arc_.request(self.api, "HEAD", ids, background=background)
            arc_.tick(self.api)
            seen.extend(self.run_and_spy(n))
            req = self.req(n)
            self.assertEqual(req["state"], "done")
            self.assertIsNone(req["error"])
            self.assertEqual(req["results"], {ids[0]: "passed"})
        self.assertEqual([(c[0], c[1]) for c in seen], [("tests", "run"), ("tests", "run")])
        self.assertEqual(seen[0][2][:2], ["--parallel", "0"])  # background: one slot only
        self.assertNotIn("--parallel", seen[1][2])  # foreground: may borrow slots
        self.assertIn("--ids-file", seen[0][2])
        self.assertIn("--ids-file", seen[1][2])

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

    # --- the index and the retention ---

    LONG_AGO = "2020-01-01T00:00:00+00:00"

    def test_a_round_reads_the_live_requests_never_the_history(self):
        """A steady producer's finished requests are history: once the index has them, a round reads the requests
        still live and the numbers given since, never a finished one nor the retention's candidates, and its index
        holds no history; so its cost does not grow with the history. An index lost is built again from it, once."""
        for _ in range(8):
            n = arc_.request(self.api, self.head, ["fake:t1"], background=True, hold="sweep")
            self.put(n, state="done", ended=arc_.now())
            arc_.release(self.api, n, "sweep")
        waiting = arc_.request(self.api, self.head, ["fake:t2"])
        arc_.tick(self.api)  # no slot was made: it waits; the retention's pass keeps the 8 (too young)
        real, read = arc_.load, []

        def load(api, n):
            read.append(n)
            return real(api, n)

        def history(*a, **kw):
            raise AssertionError("a round went through the history")
        with mock.patch.multiple(arc_, load=load, numbers=history, finished_lines=history):
            arc_.tick(self.api)
            new = arc_.request(self.api, self.head, ["fake:t3"])
            arc_.tick(self.api)
        self.assertEqual(set(read), {waiting, new})
        root = arc_.store(self.api).path
        index = json.loads((root / arc_.INDEX).read_text(encoding="utf-8"))
        self.assertEqual((set(index), index["seen"], index["live"]), ({"seen", "live", "swept"}, new, [waiting, new]))
        (root / arc_.INDEX).unlink()
        (root / arc_.FINISHED).unlink()
        arc_.tick(self.api)
        idx = arc_.Index.of(self.api)
        self.assertEqual((idx.seen, idx.live), (new, {waiting, new}))
        candidates = arc_.finished_lines((root / arc_.FINISHED).read_text(encoding="utf-8"))
        self.assertEqual(sorted(candidates), list(range(1, 9)))

    def test_a_request_an_older_copy_numbered_is_found_and_its_number_never_given_again(self):
        """An older ARC copy numbers a request past the highest top-level N.json and writes no last.json: the next
        round finds it above the index's `seen`, and the next number is past it."""
        root = arc_.store(self.api).path
        n = arc_.request(self.api, self.head, ["fake:t1"])
        arc_.tick(self.api)
        (root / f"{n + 1}.json").write_text(json.dumps({**self.req(n), "id": n + 1}), encoding="utf-8")
        arc_.tick(self.api)
        self.assertIn(n + 1, arc_.Index.of(self.api).live)
        self.assertEqual(arc_.request(self.api, self.head, ["fake:t2"]), n + 2)

    def test_a_finished_request_past_the_retention_goes_with_its_files_once_its_holds_let_go(self):
        """Removed: old, done, every hold let go (a released one, a task's whose task is none). Kept: one a caller
        still holds, one made with no hold (no caller said it waits for nothing), one too young, the newest."""
        root, st = arc_.store(self.api).path, arc_.store(self.api)
        gone = arc_.request(self.api, self.head, ["fake:t1"], explicit=True, background=True, budget=20, key="k1",
                            hold="sweep.b0")
        kept = arc_.request(self.api, self.head, ["fake:t2"], hold="sweep.a")
        self.echo("arc", "hold", str(kept), "sweep.b1")  # another caller still waits for it
        self.assertTrue(arc_.release(self.api, kept, "sweep.a"))
        over = int(self.echo("arc", "request", "--commit", "HEAD", "--id", "fake:t3", "--hold", "task:999"))
        legacy = arc_.request(self.api, self.head, ["fake:t1"])
        fresh = arc_.request(self.api, self.head, ["fake:t2"], hold="x")
        newest = arc_.request(self.api, self.head, ["fake:t3"], hold="x")
        for n, name in ((gone, "sweep.b0"), (fresh, "x"), (newest, "x")):
            self.assertTrue(arc_.release(self.api, n, name))
        for n in (gone, kept, over, legacy, newest):
            self.put(n, state="done", ended=self.LONG_AGO)
        self.put(fresh, state="done", ended=arc_.now())
        for name in (f"{gone}.log", f"{gone}.exec.log", f"{gone}.rows.json"):
            (root / name).write_text("x", encoding="utf-8")
        arc_.tick(self.api)
        self.assertEqual(arc_.numbers(self.api), [kept, legacy, fresh, newest])  # task 999 is none: waits for nothing
        self.assertEqual(sorted(p.name for p in root.iterdir() if p.name.startswith(f"{gone}.")), [])
        self.assertFalse((root / "v3" / f"{gone}.json").exists())
        self.assertEqual(list((root / arc_.KEYS).iterdir()), [])
        self.assertFalse((st.locks_dir / f"req-{gone}.lock").exists())
        self.assertIsNone(arc_.by_key(self.api, "k1"))  # its key answers as one never used
        self.assertEqual(self.echo("arc", "show", "--key", "k1", ok=False),
                         self.echo("arc", "show", "--key", "never-used", ok=False))
        self.assertIn("no such request", self.echo("arc", "show", str(gone), ok=False))
        self.assertIn("no such request", self.echo("arc", "hold", str(gone), "x", ok=False))
        self.assertEqual(json.loads(self.echo("arc", "release", str(kept), "sweep.b1")), {"id": kept, "released": True})
        arc_.tick(self.api)  # within PRUNE seconds of the last pass: none
        self.assertEqual(arc_.numbers(self.api), [kept, legacy, fresh, newest])
        with mock.patch.object(arc_, "PRUNE", 0):
            arc_.tick(self.api)
        self.assertEqual(arc_.numbers(self.api), [legacy, fresh, newest])
        self.assertEqual(arc_.request(self.api, self.head, ["fake:t1"], key="k1"), newest + 1)

    def test_a_request_a_caller_got_without_a_hold_is_kept_whatever_holds_come_later(self):
        """A caller that made a request, or got it by its key, without a hold may read it whenever: another caller's
        hold and release never opt it into the retention. So is a record of no holds (made before them); the arc
        task's hold on one opts it in."""
        first = arc_.request(self.api, self.head, [], listing=True, key="list")  # no hold
        self.assertEqual(arc_.request(self.api, self.head, [], listing=True, key="list", hold="b"), first)
        self.assertTrue(arc_.release(self.api, first, "b"))
        self.assertEqual(arc_.request(self.api, self.head, [], listing=True, key="list"), first)
        later = arc_.request(self.api, self.head, ["fake:t1"], key="k", hold="a")
        self.assertEqual(arc_.request(self.api, self.head, ["fake:t1"], key="k"), later)  # got it with no hold
        self.assertTrue(arc_.release(self.api, later, "a"))
        old = arc_.request(self.api, self.head, ["fake:t2"])
        self.put(old, kept=False)  # a record of before holds: no holds, nothing kept it
        newest = arc_.request(self.api, self.head, ["fake:t3"])
        for n in (first, later, old):
            self.put(n, state="done", ended=self.LONG_AGO)
        self.assertEqual((self.req(first)["kept"], self.req(later)["kept"], self.req(newest)["kept"]), (True,) * 3)
        with mock.patch.object(arc_, "PRUNE", 0):
            arc_.tick(self.api)
            arc_.tick(self.api)
        self.assertEqual(arc_.numbers(self.api), [first, later, old, newest])
        self.assertFalse((arc_.store(self.api).path / arc_.FINISHED).exists())  # none is the retention's candidate
        self.assertTrue(arc_.removable(arc_.hold(self.api, old, "task:7")))  # the arc task adopts one of before

    def test_a_file_held_open_leaves_the_request_whole_and_a_key_left_behind_goes_at_the_next_pass(self):
        """Its log held open (Windows refuses to delete it): the request stays whole, its record and its key, and an
        ask with the key gets it; it goes at the next pass. A pass stopped before its key's entry went leaves the
        entry, cleared at the next pass from the candidate's line."""
        root, real = arc_.store(self.api).path, Path.unlink
        a = arc_.request(self.api, self.head, ["fake:t1"], key="ka", hold="x")
        b = arc_.request(self.api, self.head, ["fake:t2"], key="kb", hold="x")
        arc_.request(self.api, self.head, ["fake:t3"])  # the newest stays
        for n in (a, b):
            arc_.release(self.api, n, "x")
            self.put(n, state="done", ended=self.LONG_AGO)
            (root / f"{n}.log").write_text("out", encoding="utf-8")
        refused = {f"{a}.log", Path(arc_.key_file("kb")).name}

        def unlink(path, missing_ok=False):
            if path.name in refused:
                raise PermissionError(13, "in use", str(path))
            return real(path, missing_ok=missing_ok)
        with mock.patch.object(Path, "unlink", unlink), mock.patch.object(arc_, "PRUNE", 0):
            arc_.tick(self.api)
        self.assertEqual(self.req(a)["key"], "ka")  # whole: record and key
        self.assertEqual(arc_.by_key(self.api, "ka")["id"], a)
        self.assertEqual(arc_.request(self.api, self.head, ["fake:t1"], key="ka", hold="y"), a)
        arc_.release(self.api, a, "y")
        self.assertIsNone(self.req(b))  # its records went, its key's entry did not
        self.assertTrue((root / arc_.key_file("kb")).exists())
        self.assertIsNone(arc_.by_key(self.api, "kb"))  # an entry whose request is gone is no key
        self.assertEqual(arc_.finished_lines((root / arc_.FINISHED).read_text(encoding="utf-8")),
                         {a: (self.LONG_AGO, "ka"), b: (self.LONG_AGO, "kb")})
        with mock.patch.object(arc_, "PRUNE", 0):
            arc_.tick(self.api)
        self.assertIsNone(self.req(a))
        self.assertEqual(list((root / arc_.KEYS).iterdir()), [])
        self.assertEqual((root / arc_.FINISHED).read_text(encoding="utf-8"), "")

    def test_a_round_writes_the_last_number_so_no_later_round_scans_the_history(self):
        """No last.json (an ARC before it, or lost), the retention off: the next round writes it under the enqueue
        lock, so the round after reads no history."""
        root = arc_.store(self.api).path
        for t in ("fake:t1", "fake:t2", "fake:t3"):
            last = arc_.request(self.api, self.head, [t])
        arc_.tick(self.api)
        (root / arc_.LAST).unlink()
        real, scans = arc_.numbers, []

        def numbers(api):
            scans.append(1)
            return real(api)
        with mock.patch.object(arc_, "retention", return_value=None), mock.patch.object(arc_, "numbers", numbers):
            arc_.tick(self.api)
            self.assertEqual((len(scans), arc_.given(self.api)), (1, last))
            arc_.tick(self.api)
        self.assertEqual(len(scans), 1)

    def test_a_candidate_whose_note_failed_is_noted_again(self):
        """finished.log refusing the line: a round keeps the request live and notes it at the next round; a hold
        says the error, and holding again notes it (the hold saved the first time). Both then go."""
        root = arc_.store(self.api).path
        seen = arc_.request(self.api, self.head, ["fake:t1"], hold="a")
        arc_.release(self.api, seen, "a")
        old = arc_.request(self.api, self.head, ["fake:t2"])
        self.put(old, kept=False)  # a record of before holds
        arc_.request(self.api, self.head, ["fake:t3"])  # the newest stays
        for n in (seen, old):
            self.put(n, state="done", ended=self.LONG_AGO)
        kind = type(arc_.store(self.api))
        real = kind.append

        def append(st, rel, line):
            if rel == arc_.FINISHED:
                raise OSError(28, "no space")
            return real(st, rel, line)
        full = mock.patch.object(kind, "append", append)

        def candidates():
            path = root / arc_.FINISHED
            return set(arc_.finished_lines(path.read_text(encoding="utf-8"))) if path.exists() else set()
        with full:
            arc_.tick(self.api)
        self.assertIn(seen, arc_.Index.of(self.api).live)
        arc_.tick(self.api)
        self.assertNotIn(seen, arc_.Index.of(self.api).live)
        self.assertEqual(candidates(), {seen})
        with full, self.assertRaisesRegex(arc_.ArcError, "hold it again"):
            arc_.hold(self.api, old, "b")
        self.assertEqual(self.req(old)["holds"], {"b": None})
        self.assertEqual(candidates(), {seen})
        arc_.hold(self.api, old, "b")
        self.assertEqual(candidates(), {seen, old})
        arc_.release(self.api, old, "b")
        with mock.patch.object(arc_, "PRUNE", 0):
            arc_.tick(self.api)
        self.assertEqual((self.req(seen), self.req(old)), (None, None))

    def test_a_removal_waits_for_an_ask_with_the_key_so_the_ask_never_answers_a_removed_number(self):
        n = arc_.request(self.api, self.head, ["fake:t1"], key="k1", hold="a")
        arc_.release(self.api, n, "a")
        self.put(n, state="done", ended=self.LONG_AGO)
        real, inside, go, asked, outcome = arc_.keyed, threading.Event(), threading.Event(), [], []

        def keyed(api, key):
            got = real(api, key)
            inside.set()
            go.wait(5)
            return got
        with mock.patch.object(arc_, "keyed", keyed):
            asker = threading.Thread(target=lambda: asked.append(
                arc_.request(self.api, self.head, ["fake:t1"], key="k1", hold="b")))
            asker.start()
            self.assertTrue(inside.wait(5))
            remover = threading.Thread(target=lambda: outcome.append(arc_.remove(self.api, n, arc_.Holds(self.api))))
            remover.start()
            remover.join(0.3)
            self.assertTrue(remover.is_alive())  # the removal waits for the ask's enqueue lock
            go.set()
            asker.join(5)
            remover.join(5)
        self.assertEqual((asked, outcome), ([n], ["held"]))  # the ask's hold came first
        self.assertEqual(self.req(n)["holds"], {"a": mock.ANY, "b": None})

    def test_a_task_hold_names_a_task_number_and_a_stored_one_no_task_can_have_waits_for_nothing(self):
        for bad in ("task:0", "task:x", "task:", f"task:{2 ** 63}"):
            with self.assertRaisesRegex(arc_.ArcError, "hold"):
                arc_.request(self.api, self.head, ["fake:t1"], hold=bad)
        n = arc_.request(self.api, self.head, ["fake:t1"])
        self.put(n, state="done", ended=self.LONG_AGO, holds={f"task:{2 ** 63}": None}, kept=False)  # before the check
        arc_.request(self.api, self.head, ["fake:t2"])  # a newer one: request n is not the newest
        arc_.tick(self.api)
        self.assertIsNone(self.req(n))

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

    def test_the_task_holds_its_request_until_the_task_is_finished(self):
        tid = self.add_task()
        self.step("prepare", tid)
        self.assertEqual(self.req(1)["holds"], {f"task:{tid}": None})
        self.put(1, state="done", results={"fake:t1": "passed", "fake:t2": "passed"}, ended=self.LONG_AGO)
        arc_.request(self.api, self.head, ["fake:t3"])  # a newer one: request 1 is not the newest
        arc_.tick(self.api)
        self.assertIsNotNone(self.req(1))  # past the retention, but its task still waits for it
        self.step("finish", tid)
        self.assertEqual(self.task(tid)["status"], "done")
        with mock.patch.object(arc_, "PRUNE", 0):
            arc_.tick(self.api)
        self.assertIsNone(self.req(1))

    def test_the_task_holds_a_request_its_field_named_before_holds(self):
        n = arc_.request(self.api, self.head, ["fake:t1", "fake:t2"])
        self.put(n, kept=False)  # made before holds: no holds, nothing kept it
        tid = self.add_task(request=n)
        self.assertEqual(self.step("prepare", tid), {"wait": f"ARC request {n} queued"})
        self.assertEqual(self.req(n)["holds"], {f"task:{tid}": None})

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
