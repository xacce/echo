import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from echo_lib.install import install
from tests.helpers import git, tags
from tests.test_slots import FAKE_GH, out

SOURCE = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("tests_script", SOURCE / "bundles/tests/files/scripts/tests.py")
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)

# Tests are lines `ID TAG ...` in *.fake files; FAKE_FAIL fails ids, FAKE_DROP leaves one out of the report,
# FAKE_SECONDS=id=N,... reports those times, FAKE_SLEEP=id=N,... sleeps that long on them. A `group=G` word puts the
# test into the group G; FAKE_GROUP_SECONDS=G=N,... reports N as the wall time of G in each call that ran it. The run
# log gets the ids of each call and the folder it ran in.
FAKE_ADAPTER = """import json, os, subprocess, sys, time
from pathlib import Path
from unittest import mock
files = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.fake"],
                       capture_output=True, text=True).stdout.split()
if sys.argv[1] == "list":
    items = []
    for f in files:
        for line in Path(f).read_text().splitlines():
            if line.strip():
                tid, *words = line.split()
                tags = [w for w in words if not w.startswith("group=")]
                group = next((w[6:] for w in words if w.startswith("group=")), None)
                items.append({"id": tid, "file": f, "tags": tags, **({"group": group} if group else {})})
    print(json.dumps(items))
else:
    ids = Path(sys.argv[2]).read_text().split()
    with open(os.environ["FAKE_RUN_LOG"], "a") as f:
        f.write(" ".join(ids) + "\\n")
    if os.environ.get("FAKE_WHERE_LOG"):
        with open(os.environ["FAKE_WHERE_LOG"], "a") as f:
            f.write(os.getcwd() + "\\n")
    pairs = lambda k: dict(x.split("=") for x in os.environ.get(k, "").split(",") if x)
    for i, sec in pairs("FAKE_SLEEP").items():
        if i in ids:
            time.sleep(float(sec))
    fail, seconds = os.environ.get("FAKE_FAIL", "").split(","), pairs("FAKE_SECONDS")
    group_of = {}
    for f in files:
        for line in Path(f).read_text().splitlines():
            tid, *words = line.split() or [""]
            group_of[tid] = next((w[6:] for w in words if w.startswith("group=")), None)
    walls = pairs("FAKE_GROUP_SECONDS")
    report = {i: {"result": "failed" if i in fail else "passed", "seconds": float(seconds.get(i, 0.1))}
              for i in ids if i != os.environ.get("FAKE_DROP")}
    ran = {group_of.get(i) for i in ids} & set(walls)
    if ran:
        report["$groups"] = {g: {"seconds": float(walls[g])} for g in ran}
    Path(sys.argv[3]).write_text(json.dumps(report))
"""


def make(tid: str, group: str = "") -> "script.Test":
    return script.Test(f"fake:{tid}", "fake", "f.fake", frozenset({"fast"}), group)


@tags("fast")
class GroupTests(unittest.TestCase):
    def test_a_test_without_a_group_is_its_own(self):
        self.assertEqual(make("a").group_id, "fake:a")
        self.assertEqual(make("a", "G").group_id, "fake:G")
        self.assertNotEqual(make("a", "G").group_id, script.Test("other:a", "other", "f", frozenset(), "G").group_id)

    def test_a_split_never_divides_a_group(self):
        tests = ([make(f"g{i}", "G") for i in range(5)] + [make(f"h{i}", "H") for i in range(3)]
                 + [make(f"l{i}") for i in range(4)])
        for n in (2, 3, 5):
            parts = script.split(tests, n, lambda g: float(len(g)))
            for group in ("G", "H"):
                holding = [p for p in parts if any(t.group == group for t in p)]
                self.assertEqual(len(holding), 1, (n, group))
                self.assertEqual(sum(t.group == group for t in holding[0]), 5 if group == "G" else 3)
            self.assertEqual(sorted(t.id for p in parts for t in p), sorted(t.id for t in tests))

    def test_the_parts_are_balanced_by_the_cost_of_groups(self):
        tests = [make(f"g{i}", "G") for i in range(4)] + [make(f"l{i}") for i in range(4)]
        parts = script.split(tests, 2, lambda g: 10.0 * len(g))  # the group (40) against the four others (10 each)
        self.assertEqual(sorted(len(p) for p in parts), [4, 4])

    def test_without_groups_each_test_is_split_on_its_own_time(self):
        tests = [make(f"l{i}") for i in range(6)]
        cost = {t.id: c for t, c in zip(tests, (9.0, 1.0, 1.0, 1.0, 1.0, 1.0))}
        parts = script.split(tests, 2, lambda g: sum(cost[t.id] for t in g))
        self.assertEqual([[t.id for t in p] for p in parts], [["fake:l0"], [f"fake:l{i}" for i in range(1, 6)]])

    def test_an_exclusive_test_of_a_group_still_runs_alone(self):
        alone = script.Test("fake:x", "fake", "f.fake", frozenset({"fast", "exclusive"}), "G")
        tests = [make("a", "G"), alone, make("b", "G")]
        got = [[t.id for t in group] for _, group in script.batches(tests)]
        self.assertEqual(got, [["fake:a", "fake:b"], ["fake:x"]])

    def test_the_cost_of_a_group_is_its_wall_time_against_its_tests(self):
        tests = [make("a", "G"), make("b", "G"), make("c", "H"), make("d")]
        results = {i: {"result": "passed", "seconds": sec} for i, sec in
                   (("fake:a", 1.0), ("fake:b", 0.5), ("fake:c", 0.2), ("fake:d", 0.2))}
        walls = {"fake:G": {"seconds": 5.0, "setup": 3.0}, "fake:fake:gone": {"seconds": 9.0, "setup": None},
                 "fake:d": {"seconds": 0.3, "setup": None}}  # H reported nothing: no cost
        costs = {c["group"]: c for c in script.group_costs(results, tests, walls)}
        self.assertEqual(costs["fake:G"], {"group": "fake:G", "wall": 5.0, "tests": 1.5, "count": 2, "setup": 3.0})
        self.assertEqual((costs["fake:d"]["count"], costs["fake:d"]["setup"]), (1, None))
        self.assertEqual(sorted(costs), ["fake:G", "fake:d"])
        self.assertEqual(script.cost_line(costs["fake:G"]), "fake:G: 5.0s wall, 1.5s in its 2 tests, 3.0s setup")
        self.assertEqual(script.cost_line(costs["fake:d"]), "fake:d: 0.3s wall, 0.2s in its 1 test, 0.1s overhead")

    def test_a_group_run_in_two_calls_costs_their_sum(self):
        """An exclusive test of a class runs in a call of its own, with its own fixtures."""
        tests = [make("a", "G"), make("b", "G")]
        walls: dict = {}
        script.add_walls(walls, {"fake:G": {"seconds": 5.0, "setup": 4.0}})  # the shared call
        script.add_walls(walls, {"fake:G": {"seconds": 20.0, "setup": 19.0}})  # the exclusive test's call
        self.assertEqual(walls["fake:G"], {"seconds": 25.0, "setup": 23.0})
        results = {"fake:a": {"result": "passed", "seconds": 0.5}, "fake:b": {"result": "passed", "seconds": 0.5}}
        (cost,) = script.group_costs(results, tests, walls)
        self.assertEqual((cost["wall"], cost["tests"], cost["setup"]), (25.0, 1.0, 23.0))
        script.add_walls(walls, {"fake:G": {"seconds": 1.0, "setup": None}})  # a call that does not tell its setup
        self.assertEqual(walls["fake:G"], {"seconds": 26.0, "setup": 23.0})

    def test_a_group_with_a_test_that_did_not_pass_has_no_cost(self):
        tests = [make("a", "G"), make("b", "G"), make("c", "H"), make("d", "I")]
        results = {"fake:a": {"result": "passed", "seconds": 0.1}, "fake:b": {"result": "failed", "seconds": 0.0},
                   "fake:c": {"result": "too-slow", "seconds": 9.0}, "fake:d": {"result": "skipped", "seconds": 0.0}}
        walls = {g: {"seconds": 10.0, "setup": 9.0} for g in ("fake:G", "fake:H", "fake:I")}
        self.assertEqual([c["group"] for c in script.group_costs(results, tests, walls)], ["fake:I"])
        results.pop("fake:d")  # missing from the report
        self.assertEqual(script.group_costs(results, tests, walls), [])

    def runs_in(self, d: str) -> "script.Runs":
        runs = object.__new__(script.Runs)
        runs.groups_path, runs.by_group = Path(d) / "echo-tests" / "groups.json", {}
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
            before = {"group": "fake:G", "wall": 20.0, "tests": 10.0, "count": 10, "setup": 8.0}
            runs.keep_groups([before], {"fake:G": 10})
            now = {"group": "fake:G", "wall": 12.0, "tests": 6.0, "count": 6, "setup": 5.0}
            runs.keep_groups([now], {"fake:G": 6})
            self.assertEqual(runs.by_group["fake:G"], now)

    def test_the_size_of_a_group_is_what_the_adapter_lists(self):
        listed = [{"id": "a", "file": "f", "group": "G"}, {"id": "b", "file": "f", "group": "G"},
                  {"id": "c", "file": "f"}]
        done = types.SimpleNamespace(returncode=0, stdout=json.dumps(listed), stderr="")
        with mock.patch.object(script, "adapters", return_value=[Path("fake.py")]):
            with mock.patch.object(script.subprocess, "run", return_value=done):
                tests = script.discover()
        self.assertEqual([(t.id, t.group_size) for t in tests], [("fake:a", 2), ("fake:b", 2), ("fake:c", 1)])

    def test_runs_that_overlap_keep_the_costs_of_both(self):
        """Two runs load the file before either writes (two slots); neither loses the other's groups."""
        with tempfile.TemporaryDirectory() as d:
            first, second = self.runs_in(d), self.runs_in(d)
            first.by_group = second.by_group = {}  # both loaded an empty file
            first.keep_groups([{"group": "fake:A", "wall": 4.0, "tests": 1.0, "count": 1, "setup": 3.0}])
            second.keep_groups([{"group": "fake:B", "wall": 6.0, "tests": 1.0, "count": 1, "setup": 5.0}])
            got = json.loads(first.groups_path.read_text(encoding="utf-8"))
            self.assertEqual(sorted(got), ["fake:A", "fake:B"])
            self.assertEqual(sorted(second.by_group), ["fake:A", "fake:B"])
            self.assertEqual([p.name for p in first.groups_path.parent.iterdir()], ["groups.json"])  # no temp left

    def test_a_torn_or_unreadable_file_is_read_as_empty_and_replaced_whole(self):
        with tempfile.TemporaryDirectory() as d:
            runs = self.runs_in(d)
            runs.groups_path.parent.mkdir(parents=True)
            runs.groups_path.write_text('{"fake:A": {"wa', encoding="utf-8")
            self.assertEqual(runs.read_groups(), {})
            runs.keep_groups([{"group": "fake:B", "wall": 6.0, "tests": 1.0, "count": 1, "setup": 5.0}])
            self.assertEqual(list(json.loads(runs.groups_path.read_text(encoding="utf-8"))), ["fake:B"])

    def test_the_costliest_groups_are_shown_by_the_time_they_take_to_prepare(self):
        costs = [{"group": f"fake:g{i}", "wall": 5.0, "tests": 1.0, "count": 1, "setup": float(i)} for i in range(14)]
        costs.append({"group": "fake:quiet", "wall": 0.9, "tests": 0.1, "count": 1, "setup": None})
        shown = [c["group"] for c in script.costliest(costs)]
        self.assertEqual(shown, [f"fake:g{i}" for i in range(13, 3, -1)])  # ten, the most first, none under a second
        self.assertEqual(len(script.costliest(costs, every=True)), 15)

    def test_the_groups_of_the_selected_tests_only(self):
        runs = types.SimpleNamespace(by_group={g: {"group": g, "wall": 9.0, "tests": 1.0, "count": 1, "setup": 7.0}
                                               for g in ("fake:G", "fake:H")})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            script.cmd_groups([make("a", "G"), make("b", "G"), make("c")], runs)
        self.assertEqual(out.getvalue().splitlines(), ["fake:G: 9.0s wall, 1.0s in its 1 test, 7.0s setup"])

    def test_a_group_that_dominates_the_run_does_not_take_slots_it_cannot_use(self):
        asked = []
        script.borrow, borrow = lambda n: asked.append(n) or [], script.borrow
        script.settings, settings = lambda: {"parallel": 4}, script.settings
        self.addCleanup(setattr, script, "borrow", borrow)
        self.addCleanup(setattr, script, "settings", settings)
        runs = types.SimpleNamespace(by_test={}, by_group={})
        run = types.SimpleNamespace(limits=script.LIMITS, over=threading.Event(),
                                    call=lambda folder, adapter, ts: ({t.id: {"result": "passed"} for t in ts}, {}))
        big = script.Test("fake:big", "fake", "f.fake", frozenset({"very-slow"}), "G")  # 150s: its group dominates
        small = [make(f"s{i}") for i in range(5)]  # 1.5s each
        script.execute([big, *small], runs, run, clean=True)
        self.assertEqual(asked, [1])  # one more part holds all the small ones; four slots would only wait


class TestsBundleTests(unittest.TestCase):
    """A project with the tests bundle and the fake adapter, prepared once for the class (the install, the commit with
    its hooks and the push cost seconds) and copied for each test."""

    @classmethod
    def setUpClass(cls):
        template = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(template.cleanup)
        cls.template = Path(template.name)
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(cls.template / "origin.git")], check=True)
        repo = cls.template / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
            git(repo, "config", k, v)
        install(SOURCE, repo, ["tests"])
        adapters = repo / "_echo/scripts/test-adapters"
        adapters.mkdir()
        (adapters / "fake.py").write_text(FAKE_ADAPTER, encoding="utf-8")
        (repo / "base.fake").write_text("b1 fast\n", encoding="utf-8")
        (cls.template / "fake_gh.py").write_text(FAKE_GH, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "echo")
        git(repo, "remote", "add", "origin", str(cls.template / "origin.git"))
        git(repo, "push", "-q", "-u", "origin", "main")
        git(repo, "remote", "set-head", "origin", "main")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.origin, self.repo = self.tmp / "origin.git", self.tmp / "repo"
        shutil.copytree(self.template / "origin.git", self.origin)
        shutil.copytree(self.template / "repo", self.repo)
        shutil.copy(self.template / "fake_gh.py", self.tmp / "fake_gh.py")
        git(self.repo, "remote", "set-url", "origin", str(self.origin))
        self.runs = self.tmp / "runs.log"

    def echo(self, *args: str, **env) -> subprocess.CompletedProcess:
        # what a run of echo's own tests (matt-flow's) sets for its project must not steer this temporary project
        outer = {k: v for k, v in os.environ.items() if k not in ("ECHO_PR_BASE", "ECHO_TESTS_NOT")}
        e = {**outer, "ECHO_GH": str(self.tmp / "fake_gh.py"), "FAKE_GH_LOG": str(self.tmp / "gh.log"),
             "FAKE_RUN_LOG": str(self.runs), **env}
        return subprocess.run([sys.executable, str(self.repo / "_echo/echo.py"), *args], cwd=self.repo,
                              capture_output=True, text=True, env=e)

    def run_tests(self, *args: str, **env) -> subprocess.CompletedProcess:
        return self.echo("run", "tests", *args, **env)

    def write(self, name: str, text: str) -> None:
        (self.repo / name).write_text(text, encoding="utf-8")

    def commit(self, name: str, text: str = "x\n") -> subprocess.CompletedProcess:
        self.write(name, text)
        git(self.repo, "add", name)
        return subprocess.run(["git", "-C", str(self.repo), "commit", "-q", "-m", name], capture_output=True,
                              text=True)

    def ran(self) -> list[str]:
        return self.runs.read_text().splitlines() if self.runs.exists() else []

    @tags("very-slow")
    def test_runs_once_per_code_exclusive_alone(self):
        self.commit("more.fake", "t1 fast\nt2 slow exclusive\nt3 fast exclusive cpu-high\n")
        r = self.run_tests("run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran(), ["b1 t1", "t2", "t3"])

        r = self.run_tests("run")
        self.assertIn("4 test(s) already passed on this code", r.stdout)
        self.assertEqual(len(self.ran()), 3)

        self.commit("README.md", "docs only\n")
        self.assertEqual(self.run_tests("check").returncode, 0)
        self.run_tests("run")
        self.assertEqual(len(self.ran()), 3)

        self.commit("code.txt")
        self.assertIn("fake:t1: stale", self.run_tests("check").stdout)
        self.run_tests("run", "--tag", "fast", "--not", "exclusive")
        self.assertEqual(self.ran()[-1], "b1 t1")
        self.assertIn("fake:t1  [fast]  passed, 2 runs", self.run_tests("list").stdout)

    @tags("very-slow")
    def test_failed_and_missing_are_not_proven(self):
        self.commit("more.fake", "t1 fast\nt2 fast\n")
        r = self.run_tests("run", FAKE_FAIL="t1", FAKE_DROP="t2")
        self.assertEqual(r.returncode, 1)
        self.assertIn("failed: fake:t1", r.stdout)
        self.assertIn("missing: fake:t2", r.stdout)
        r = self.run_tests("check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("fake:t1: failed", r.stdout)
        self.assertIn("run `python _echo/echo.py run tests run`", r.stdout)
        self.run_tests("run")
        self.assertEqual(self.ran()[-1], "t1 t2")  # b1 passed already
        self.assertEqual(self.run_tests("check").returncode, 0)

    @tags("very-slow")
    def test_uncommitted_changes_are_not_recorded(self):
        self.write("wip.txt", "x\n")
        r = self.run_tests("run")
        self.assertIn("not recorded: uncommitted changes (wip.txt)", r.stdout)
        self.assertIn("fake:b1  [fast]  never, 0 runs", self.run_tests("list").stdout)
        self.write("notes.md", "x\n")
        (self.repo / "wip.txt").unlink()
        self.run_tests("run")
        self.assertIn("fake:b1  [fast]  passed, 1 run", self.run_tests("list").stdout)

    @tags("very-slow")
    def test_selection_by_tags(self):
        self.commit("more.fake", "t1 slow cpu-high\nt2 very-slow gpu-mid perf\n")
        listed = lambda *a: [l.split()[0] for l in self.run_tests("list", *a).stdout.splitlines()[:-1]]  # noqa: E731
        self.assertEqual(listed("--tag", "cpu-low"), ["fake:b1", "fake:t2"])
        self.assertEqual(listed("--tag", "perf"), ["fake:t2"])
        self.assertEqual(listed("--not", "fast", "--not", "perf"), ["fake:t1"])

    @tags("slow")
    def test_a_test_over_its_speed_limit_fails(self):
        self.commit("more.fake", "t1 fast\nt2 medium\n")
        r = self.run_tests("run", FAKE_SECONDS="t1=2,t2=2")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("too-slow: fake:t1 (2.0s > 1.5s)", r.stdout)
        self.assertNotIn("fake:t2", r.stdout)
        self.assertIn("fake:t1: too-slow", self.run_tests("check").stdout)

    @tags("slow")
    def test_over_budget_the_run_is_killed(self):
        self.commit("more.fake", "t1 fast\n")
        start = time.monotonic()
        r = self.run_tests("run", "--budget", "2", FAKE_SLEEP="t1=60")
        self.assertLess(time.monotonic() - start, 40)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("over budget: the run took longer than 2s and was killed", r.stdout)
        self.assertIn("timeout: fake:t1", r.stdout)
        self.assertIn("fake:t1  [fast]  never, 0 runs", self.run_tests("list").stdout)  # a timeout is not a run

    @tags("slow")
    def test_selection_by_id(self):
        self.commit("more.fake", "t1 fast\nt2 fast\n")
        self.assertEqual(self.run_tests("run", "--id", "fake:t2").returncode, 0)
        self.assertEqual(self.ran(), ["t2"])
        r = self.run_tests("run", "--id", "fake:nope")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no such tests: fake:nope", r.stderr)

    @tags("slow")
    def test_a_long_run_borrows_free_slots(self):
        install(SOURCE, self.repo, ["slots"])
        (self.repo / "_echo/config.json").write_text(json.dumps({"slots": 2}), encoding="utf-8")
        self.commit("more.fake", "".join(f"t{i} very-slow group={'AB'[i // 3]}\n" for i in range(6)))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "slots")
        self.assertEqual(self.echo("run", "slots", "init").returncode, 0)
        self.assertEqual(self.echo("run", "slots", "reserve", "busy").returncode, 0)  # one slot is taken
        where = self.tmp / "where.log"
        r = self.run_tests("run", FAKE_WHERE_LOG=str(where))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("running in parallel: this folder and 1 slot(s)", r.stdout)
        self.assertEqual(sorted(" ".join(self.ran()).split()), sorted(["b1"] + [f"t{i}" for i in range(6)]))
        for group in ({"t0", "t1", "t2"}, {"t3", "t4", "t5"}):  # a group went whole into one call
            self.assertEqual(sum(bool(group & set(call.split())) for call in self.ran()), 1, self.ran())
        self.assertEqual(len({Path(l).resolve() for l in where.read_text().splitlines()}), 2)
        status = self.echo("run", "slots", "status").stdout
        self.assertNotIn("tests-", status)  # the borrowed slot is free again
        self.assertIn("busy", status)

    @tags("slow")
    def test_the_cost_of_a_group_is_printed_and_kept(self):
        self.commit("more.fake", "t1 fast group=G\nt2 fast group=G\nt3 fast group=H\nt4 fast\n")
        self.assertIn("fake:t1  [fast]  group G  never, 0 runs", self.run_tests("list").stdout)
        none = self.run_tests("groups")  # nothing known yet: no numbers, no error
        self.assertEqual((none.returncode, none.stdout), (0, ""))
        r = self.run_tests("run", FAKE_GROUP_SECONDS="G=4,H=0.5", FAKE_SECONDS="t1=0.5,t2=0.5,t3=0.1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("fake:G: 4.0s wall, 1.0s in its 2 tests, 3.0s overhead", r.stdout)
        self.assertNotIn("fake:H", r.stdout)  # prepared in under a second: not worth a line
        shown = self.run_tests("groups", "--id", "fake:t2", "--id", "fake:t4").stdout  # t4: no group, no time
        self.assertEqual(shown.splitlines(), ["fake:G: 4.0s wall, 1.0s in its 2 tests, 3.0s overhead"])
        self.assertIn("fake:H: 0.5s wall", self.run_tests("groups", "--id", "fake:t3", "--all").stdout)

    @tags("slow")
    def test_unclassified_tests_block_commit_and_run(self):
        r = self.commit("bad.fake", "t1 cpu-high cpu-low\n")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("fake:t1 (bad.fake): needs exactly one speed tag", r.stderr + r.stdout)
        self.assertIn("several cpu levels: cpu-low, cpu-high", r.stderr + r.stdout)
        r = self.run_tests("run")
        self.assertEqual(r.returncode, 1)
        self.assertIn("tag them first", r.stderr)
        self.assertEqual(self.ran(), [])
        self.assertEqual(self.commit("bad.fake", "t1 fast cpu-high\n").returncode, 0)

    @tags("slow")
    def test_pr_needs_the_task_tests(self):
        self.assertEqual(self.echo("run", "pr", "start", "t1").returncode, 0)
        self.commit("task.fake", "n1 fast\n")
        r = self.echo("run", "pr", "open", "--title", "F")
        self.assertEqual(r.returncode, 1)
        self.assertIn("fake:n1: never", r.stderr)
        self.assertIn("run tests run --task", r.stderr)
        self.assertNotIn("fake:b1", r.stderr)

        self.assertEqual(self.run_tests("run", "--task").returncode, 0)
        self.assertEqual(self.ran(), ["n1"])
        r = self.echo("run", "pr", "open", "--title", "F")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("refs/heads/task/t1", out(self.origin, "ls-remote", "--heads", "."))


if __name__ == "__main__":
    unittest.main()
