"""tests.engine without a project: groups and their costs, the split between slots, the bounds of `adapter`, a call
of an adapter. The engine's API is a stand-in that runs an adapter as a Python script."""
import contextlib
import io
import json
import random
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from echo.stores import Store
from echo.testkit import module
from fixture import scripts_api

engine = module("tests.engine")


def make(tid: str, group: str = "") -> "engine.Test":
    return engine.Test(f"fake:{tid}", "fake", "f.fake", frozenset(), engine.Speed("fast", 0.1, 5), group)


def journal_in(d: str) -> Store:
    return Store("tests", "journal", {"format": 1}, Path(d) / "journal").open()


class GroupTests(unittest.TestCase):
    tags = ("cpu-low", "disk-low")

    def fake_run(self, parallel=None):
        runs = types.SimpleNamespace(by_test={}, by_group={}, head="HEAD",
                                     actuality=types.SimpleNamespace(of=lambda branch: {}))
        run = types.SimpleNamespace(limits=engine.LIMITS, over=threading.Event(), parallel=parallel, clock=None,
                                    cap=1.0, left=lambda: None, finish=lambda: None, unordered=set(), deep=True,
                                    timeout=0.0, timeouts={}, bound=lambda t: 0.0, own_bound=lambda tid: None,
                                    call=lambda folder, adapter, ts, slots=0: ({t.id: {"result": "passed"} for t in ts}, {}))
        return runs, run

    def slots_asked(self, todo, parallel=None, setting=4) -> list[int]:
        """The borrow calls of one execute of TODO: run.parallel is PARALLEL, the machine setting is SETTING."""
        asked: list[int] = []
        runs, run = self.fake_run(parallel)
        with mock.patch.multiple(engine, borrow=lambda n: asked.append(n) or [],
                                 settings=lambda: {"parallel": setting}):
            engine.execute(todo, runs, run, clean=True)
        return asked

    def test_a_test_without_a_group_is_its_own(self):
        self.assertEqual(make("a").group_id, "fake:a")
        self.assertEqual(make("a", "G").group_id, "fake:G")
        other = engine.Test("other:a", "other", "f", frozenset(), group="G")
        self.assertNotEqual(make("a", "G").group_id, other.group_id)

    def test_a_split_never_divides_a_group(self):
        tests = ([make(f"g{i}", "G") for i in range(5)] + [make(f"h{i}", "H") for i in range(3)]
                 + [make(f"l{i}") for i in range(4)])
        for n in (2, 3, 5):
            parts = engine.split(tests, n, lambda g: float(len(g)))
            for group in ("G", "H"):
                holding = [p for p in parts if any(t.group == group for t in p)]
                self.assertEqual(len(holding), 1, (n, group))
                self.assertEqual(sum(t.group == group for t in holding[0]), 5 if group == "G" else 3)
            self.assertEqual(sorted(t.id for p in parts for t in p), sorted(t.id for t in tests))

    def test_the_parts_are_balanced_by_the_cost_of_groups(self):
        tests = [make(f"g{i}", "G") for i in range(4)] + [make(f"l{i}") for i in range(4)]
        parts = engine.split(tests, 2, lambda g: 10.0 * len(g))  # the group (40) against the four others (10 each)
        self.assertEqual(sorted(len(p) for p in parts), [4, 4])

    def test_without_groups_each_test_is_split_on_its_own_time(self):
        tests = [make(f"l{i}") for i in range(6)]
        cost = {t.id: c for t, c in zip(tests, (9.0, 1.0, 1.0, 1.0, 1.0, 1.0))}
        parts = engine.split(tests, 2, lambda g: sum(cost[t.id] for t in g))
        self.assertEqual([[t.id for t in p] for p in parts], [["fake:l0"], [f"fake:l{i}" for i in range(1, 6)]])

    def test_an_exclusive_test_of_a_group_still_runs_alone(self):
        alone = engine.Test("fake:x", "fake", "f.fake", frozenset({"exclusive"}), group="G")
        tests = [make("a", "G"), alone, make("b", "G")]
        got = [[t.id for t in group] for _, group in engine.batches(tests)]
        self.assertEqual(got, [["fake:a", "fake:b"], ["fake:x"]])

    def test_the_cost_of_a_group_is_its_wall_time_against_its_tests(self):
        tests = [make("a", "G"), make("b", "G"), make("c", "H"), make("d")]
        results = {i: {"result": "passed", "seconds": sec} for i, sec in
                   (("fake:a", 1.0), ("fake:b", 0.5), ("fake:c", 0.2), ("fake:d", 0.2))}
        walls = {"fake:G": {"seconds": 5.0, "setup": 3.0}, "fake:fake:gone": {"seconds": 9.0, "setup": None},
                 "fake:d": {"seconds": 0.3, "setup": None}}  # H reported nothing: no cost
        costs = {c["group"]: c for c in engine.group_costs(results, tests, walls)}
        self.assertEqual(costs["fake:G"], {"group": "fake:G", "wall": 5.0, "tests": 1.5, "count": 2, "setup": 3.0})
        self.assertEqual((costs["fake:d"]["count"], costs["fake:d"]["setup"]), (1, None))
        self.assertEqual(sorted(costs), ["fake:G", "fake:d"])
        self.assertEqual(engine.cost_line(costs["fake:G"]), "fake:G: 5.0s wall, 1.5s in its 2 tests, 3.0s setup")
        self.assertEqual(engine.cost_line(costs["fake:d"]), "fake:d: 0.3s wall, 0.2s in its 1 test, 0.1s overhead")

    def test_a_group_run_in_two_calls_costs_their_sum(self):
        """An exclusive test of a class runs in a call of its own, with its own fixtures."""
        tests = [make("a", "G"), make("b", "G")]
        walls: dict = {}
        engine.add_walls(walls, {"fake:G": {"seconds": 5.0, "setup": 4.0}})  # the shared call
        engine.add_walls(walls, {"fake:G": {"seconds": 20.0, "setup": 19.0}})  # the exclusive test's call
        self.assertEqual(walls["fake:G"], {"seconds": 25.0, "setup": 23.0, "setups": [4.0, 19.0],
                                           "calls": [{"wall": 5.0, "tests": None, "setup": 4.0},
                                                     {"wall": 20.0, "tests": None, "setup": 19.0}]})
        results = {"fake:a": {"result": "passed", "seconds": 0.5}, "fake:b": {"result": "passed", "seconds": 0.5}}
        (cost,) = engine.group_costs(results, tests, walls)
        self.assertEqual((cost["wall"], cost["tests"], cost["setup"]), (25.0, 1.0, 23.0))
        engine.add_walls(walls, {"fake:G": {"seconds": 1.0, "setup": None}})  # a call that does not tell its setup
        self.assertEqual(walls["fake:G"], {"seconds": 26.0, "setup": 23.0, "setups": [4.0, 19.0],
                                           "calls": [{"wall": 5.0, "tests": None, "setup": 4.0},
                                                     {"wall": 20.0, "tests": None, "setup": 19.0},
                                                     {"wall": 1.0, "tests": None, "setup": None}]})

    def test_a_group_with_a_test_that_did_not_pass_has_no_cost(self):
        tests = [make("a", "G"), make("b", "G"), make("c", "H"), make("d", "I")]
        results = {"fake:a": {"result": "passed", "seconds": 0.1}, "fake:b": {"result": "failed", "seconds": 0.0},
                   "fake:c": {"result": "too-slow", "seconds": 9.0}, "fake:d": {"result": "skipped", "seconds": 0.0}}
        walls = {g: {"seconds": 10.0, "setup": 9.0} for g in ("fake:G", "fake:H", "fake:I")}
        self.assertEqual([c["group"] for c in engine.group_costs(results, tests, walls)], ["fake:I"])
        results.pop("fake:d")  # missing from the report
        self.assertEqual(engine.group_costs(results, tests, walls), [])

    def runs_in(self, d: str) -> "engine.Runs":
        runs = object.__new__(engine.Runs)
        runs.store = journal_in(d)
        runs.groups_path, runs.by_group = runs.store.path / "groups.json", {}
        return runs

    def test_a_rerun_of_fewer_tests_than_the_group_has_updates_only_the_setup(self):
        size = {"fake:G": 10}  # the adapter lists ten tests in the group
        with tempfile.TemporaryDirectory() as d:
            runs = self.runs_in(d)
            full = {"group": "fake:G", "wall": 20.0, "tests": 10.0, "count": 10, "setup": 8.0}
            runs.keep_groups([full], size)
            runs.keep_groups([{"group": "fake:G", "wall": 3.0, "tests": 0.5, "count": 1, "setup": 2.5}], size)
            self.assertEqual(runs.by_group["fake:G"], {**full, "setup": 2.5})
            runs.keep_groups([{"group": "fake:G", "wall": 3.0, "tests": 0.5, "count": 1, "setup": None}], size)
            self.assertEqual(runs.by_group["fake:G"]["setup"], 2.5)  # a rerun that does not tell it keeps the old
            runs.keep_groups([{"group": "fake:G", "wall": 21.0, "tests": 11.0, "count": 10, "setup": 9.0}], size)
            self.assertEqual(json.loads(runs.groups_path.read_text(encoding="utf-8")),
                             {"fake:G": {"group": "fake:G", "wall": 21.0, "tests": 11.0, "count": 10, "setup": 9.0}})

    def test_a_group_that_lost_tests_gets_its_new_numbers(self):
        """The record held ten tests; someone deleted four; a run of the whole class is not partial."""
        with tempfile.TemporaryDirectory() as d:
            runs = self.runs_in(d)
            runs.keep_groups([{"group": "fake:G", "wall": 20.0, "tests": 10.0, "count": 10, "setup": 8.0}],
                             {"fake:G": 10})
            now = {"group": "fake:G", "wall": 12.0, "tests": 6.0, "count": 6, "setup": 5.0}
            runs.keep_groups([now], {"fake:G": 6})
            self.assertEqual(runs.by_group["fake:G"], now)

    def test_the_size_of_a_group_is_what_the_adapter_lists(self):
        listed = [{"id": "a", "file": "f", "group": "G"}, {"id": "b", "file": "f", "group": "G"},
                  {"id": "c", "file": "f"}]
        done = types.SimpleNamespace(returncode=0, stdout=json.dumps(listed), stderr="")
        fake = engine.Adapter("fake", "local", "fake", "local:fake")
        with mock.patch.multiple(engine, adapters=lambda: [fake], API=scripts_api(Path("."))), \
                mock.patch.object(engine.subprocess, "run", return_value=done):
            tests = engine.discover()
        self.assertEqual([(t.id, t.group_size) for t in tests], [("fake:a", 2), ("fake:b", 2), ("fake:c", 1)])

    def test_runs_that_overlap_keep_the_costs_of_both(self):
        """Two runs load the file before either writes (two slots); neither loses the other's groups."""
        with tempfile.TemporaryDirectory() as d:
            first, second = self.runs_in(d), self.runs_in(d)
            first.keep_groups([{"group": "fake:A", "wall": 4.0, "tests": 1.0, "count": 1, "setup": 3.0}])
            second.keep_groups([{"group": "fake:B", "wall": 6.0, "tests": 1.0, "count": 1, "setup": 5.0}])
            got = json.loads(first.groups_path.read_text(encoding="utf-8"))
            self.assertEqual(sorted(got), ["fake:A", "fake:B"])
            self.assertEqual(sorted(second.by_group), ["fake:A", "fake:B"])
            self.assertEqual(sorted(p.name for p in first.store.path.iterdir() if not p.name.startswith(".")),
                             ["groups.json"])  # no temp left

    def test_a_torn_or_unreadable_file_is_read_as_empty_and_replaced_whole(self):
        with tempfile.TemporaryDirectory() as d:
            runs = self.runs_in(d)
            runs.groups_path.write_text('{"fake:A": {"wa', encoding="utf-8")
            self.assertEqual(runs.read_groups(), {})
            runs.keep_groups([{"group": "fake:B", "wall": 6.0, "tests": 1.0, "count": 1, "setup": 5.0}])
            self.assertEqual(list(json.loads(runs.groups_path.read_text(encoding="utf-8"))), ["fake:B"])

    def test_the_costliest_groups_are_shown_by_the_time_they_take_to_prepare(self):
        costs = [{"group": f"fake:g{i}", "wall": 5.0, "tests": 1.0, "count": 1, "setup": float(i)} for i in range(14)]
        costs.append({"group": "fake:quiet", "wall": 0.9, "tests": 0.1, "count": 1, "setup": None})
        shown = [c["group"] for c in engine.costliest(costs)]
        self.assertEqual(shown, [f"fake:g{i}" for i in range(13, 3, -1)])  # ten, the most first, none under a second
        self.assertEqual(len(engine.costliest(costs, every=True)), 15)

    def test_the_groups_of_the_selected_tests_only(self):
        runs = types.SimpleNamespace(by_group={g: {"group": g, "wall": 9.0, "tests": 1.0, "count": 1, "setup": 7.0}
                                               for g in ("fake:G", "fake:H")})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            engine.cmd_groups([make("a", "G"), make("b", "G"), make("c")], runs)
        self.assertEqual(out.getvalue().splitlines(), ["fake:G: 9.0s wall, 1.0s in its 1 test, 7.0s setup"])

    def test_a_group_that_dominates_the_run_does_not_take_slots_it_cannot_use(self):
        big = engine.Test("fake:big", "fake", "f.fake", frozenset(), engine.Speed("very-slow", 100.0, 5),
                          "G")  # 150s: its group dominates
        small = [make(f"s{i}") for i in range(5)]  # 1.5s each
        self.assertEqual(self.slots_asked([big, *small]), [1])  # one part for all small; four slots would only wait

    def test_the_run_cap_lowers_but_never_raises_the_setting_parallel(self):
        todo = [make(f"s{i}", f"G{i}") for i in range(40)]  # 60s in 40 groups: worth slots by the setting
        for setting, parallel, asked in ((4, None, [4]), (4, 0, [0]), (4, 2, [2]), (0, 4, [0]), (2, 4, [2])):
            self.assertEqual(self.slots_asked(todo, parallel=parallel, setting=setting), asked, (setting, parallel))

    def test_the_filler_window_also_keeps_the_smaller_parallel_cap(self):
        todo = [make(f"s{i}", f"G{i}") for i in range(40)]

        def window_factory(_budget, limits, cap=1.0, clock=None, parallel=None, deep=True, timeout=0.0,
                           timeouts=None):
            _, window = self.fake_run(parallel)
            window.limits, window.cap = limits, cap
            return window
        for setting, parallel, asked in ((4, 0, [0]), (0, 4, [0]), (4, 2, [2])):
            got: list[int] = []
            runs, run = self.fake_run(parallel)
            with mock.patch.multiple(engine, borrow=lambda n: got.append(n) or [],
                                     settings=lambda: {"parallel": setting},
                                     dev_branch=lambda: "main", pick=lambda *a: todo,
                                     Run=window_factory, settle=lambda *a: [], report_moved=lambda *a, **k: None,
                                     keep_run=lambda *a: None, filler_lines=lambda *a: []):
                engine.fill(todo, runs, run, random.Random(0))
            self.assertEqual(got, asked, (setting, parallel))

    def test_a_split_run_tells_each_adapter_part_how_many_slots_it_borrowed(self):
        todo = [make(f"s{i}", f"G{i}") for i in range(40)]  # 60s: worth slots
        slots = [Path("slot1"), Path("slot2")]
        for borrowed, want in (([], 0), (slots, len(slots))):
            with self.subTest(borrowed=len(borrowed)):
                runs, run = self.fake_run()
                seen: list[tuple[Path, int]] = []

                def call(folder, adapter, tests, slots=0):
                    seen.append((folder, slots))
                    return {t.id: {"result": "passed"} for t in tests}, {}
                run.call = call
                with mock.patch.multiple(engine, borrow=lambda n, got=list(borrowed): got, give_back=lambda f: None,
                                         settings=lambda: {"parallel": 4}):
                    engine.execute(todo, runs, run, clean=True)
                self.assertEqual(len(seen), 1 + len(borrowed))  # this folder and each borrowed slot
                self.assertEqual({s for _, s in seen}, {want})


class AdapterCallTests(unittest.TestCase):
    """`adapter NAME` is bounded (the command whose job is a broken adapter may not hang on it); a run calls the
    adapter's command with the folder it runs in."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def check(self, name: str, source: str, **patches) -> tuple[int, str]:
        (self.root / f"{name}.py").write_text(source, encoding="utf-8")
        a = engine.Adapter(name, "local", name, f"local:{name}")
        err = io.StringIO()
        with mock.patch.multiple(engine, ROOT=self.root, API=scripts_api(self.root), adapters=lambda: [a],
                                 **patches), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = engine.cmd_adapter_check(name)
        return rc, err.getvalue()

    def test_a_list_that_never_answers_is_named(self):
        rc, err = self.check("slow", "import time\ntime.sleep(30)\n", LIST_TIMEOUT=0.5)
        self.assertEqual(rc, 1)
        self.assertIn("adapter slow (local:slow): list: no answer in 0.5s", err)

    def test_a_child_that_holds_the_pipes_is_killed_with_the_bound(self):
        """The child an adapter starts (dotnet's MSBuild) holds the pipes: reading them first is no bound at all."""
        started = time.monotonic()
        rc, err = self.check("holder", "import subprocess, sys, time\n"
                                       "from pathlib import Path\n"
                                       "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                                       "Path('child.pid').write_text(str(child.pid))\n"
                                       "time.sleep(60)\n", LIST_TIMEOUT=0.5)
        self.assertEqual(rc, 1)
        self.assertIn("list: no answer in 0.5s", err)
        self.assertLess(time.monotonic() - started, 10.0)  # not the child's 60s
        pid = int((self.root / "child.pid").read_text(encoding="utf-8"))
        self.assertFalse(alive_within(pid, 5.0), f"the child {pid} outlived the bound")

    def test_a_run_that_never_answers_is_named(self):
        (self.root / "a.py").write_text("", encoding="utf-8")
        rc, err = self.check("slowrun", "import json, sys, time\n"
                                        "if sys.argv[1] == 'list':\n"
                                        "    print(json.dumps([{'id': 'a', 'file': 'a.py'}]))\n"
                                        "else:\n"
                                        "    time.sleep(30)\n", check_bound=lambda: 0.5)
        self.assertEqual(rc, 1)
        self.assertIn("run a: no report in 0.5s", err)

    def test_the_one_test_gets_the_very_slow_limit_plus_a_minute(self):
        with mock.patch.object(engine, "settings", lambda: {"limits": {"very-slow": 200}}):
            self.assertEqual(engine.check_bound(), 260.0)
        with mock.patch.object(engine, "settings", lambda: {"limits": {}}):
            self.assertEqual(engine.check_bound(), engine.LIMITS["very-slow"] + 60.0)

    def test_a_call_runs_the_adapter_on_the_folder_it_is_given(self):
        """A borrowed slot is another folder: the adapter gets it as FOLDER, and its ids one a line."""
        (self.root / "own.py").write_text(
            "import json, sys\nfrom pathlib import Path\n"
            "ids = Path(sys.argv[3]).read_text().split()\n"
            "Path(sys.argv[4]).write_text(json.dumps({i: {'result': 'passed', 'seconds': 0.1, 'folder': sys.argv[2]}"
            " for i in ids}))\n", encoding="utf-8")
        slot = self.root / "slot"
        slot.mkdir()
        t = engine.Test("own:o1", "own", "f.own", frozenset())
        own = engine.Adapter("own", "local", "own", "local:own")
        with mock.patch.multiple(engine, API=scripts_api(self.root), KNOWN={"own": own}):
            results, _ = engine.Run(None, engine.LIMITS).call(slot, "own", [t])
        self.assertEqual((results[t.id]["result"], results[t.id]["folder"]), ("passed", str(slot)))

    def test_a_call_tells_the_adapter_how_many_slots_the_run_borrowed(self):
        (self.root / "own.py").write_text(
            "import json, os, sys\nfrom pathlib import Path\n"
            "ids = Path(sys.argv[3]).read_text().split()\n"
            "Path(sys.argv[4]).write_text(json.dumps({i: {'result': 'passed', 'seconds': 0.1, "
            "'slots': os.environ.get('ECHO_TEST_SLOTS')} for i in ids}))\n", encoding="utf-8")
        t = engine.Test("own:o1", "own", "f.own", frozenset())
        own = engine.Adapter("own", "local", "own", "local:own")
        with mock.patch.multiple(engine, API=scripts_api(self.root), KNOWN={"own": own}):
            solo, _ = engine.Run(None, engine.LIMITS).call(self.root, "own", [t])
            split, _ = engine.Run(None, engine.LIMITS).call(self.root, "own", [t], slots=4)
        self.assertEqual((solo[t.id]["slots"], split[t.id]["slots"]), ("0", "4"))


def alive_within(pid: int, seconds: float) -> bool:
    """True when `pid` is still running after up to `seconds`: psutil sees it; without psutil nothing does."""
    try:
        import psutil
    except ImportError:
        return False
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not psutil.pid_exists(pid):
            return False
        time.sleep(0.05)
    return True


if __name__ == "__main__":
    unittest.main()
