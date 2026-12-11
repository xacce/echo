import contextlib
import importlib.util
import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from echo_lib.install import install
from tests.helpers import git
from tests.test_slots import FAKE_GH, out

SOURCE = Path(__file__).resolve().parent.parent
SCRIPT = SOURCE / "bundles/tests/files/scripts/tests.py"
spec = importlib.util.spec_from_file_location("tests_script", SCRIPT)
tests_script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tests_script)

# Tests are lines `ID TAG ...` in *.fake files; FAKE_FAIL fails ids, FAKE_LEAK fails ids run with any other,
# FAKE_DROP leaves one out of the report, FAKE_SECONDS=id=N,... reports those times, FAKE_SLEEP=id=N,... sleeps that
# long on them, FAKE_LOAD=id=U,... reports that CPU load by others over them, the test using the rest of the cores
# (else an idle machine; FAKE_NO_LOAD: no load at all). FAKE_GROUPS=id=group,... makes each test's group and
# reports every group's wall time plus FAKE_OVERHEAD. The run log gets the ids of each call and the folder it ran
# in: a file per call (calls in parallel folders appending to one file clobber each other on Windows), read back in
# time order.
FAKE_ADAPTER = """import json, os, subprocess, sys, time
from pathlib import Path
files = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.fake"],
                       capture_output=True, text=True).stdout.split()
groups = dict(x.split("=") for x in os.environ.get("FAKE_GROUPS", "").split(",") if x)
if sys.argv[1] == "list":
    items = []
    for f in files:
        for line in Path(f).read_text().splitlines():
            if line.strip():
                tid, *tags = line.split()
                item = {"id": tid, "file": f, "tags": tags}
                if tid in groups:
                    item["group"] = groups[tid]
                items.append(item)
    print(json.dumps(items))
else:
    ids = Path(sys.argv[2]).read_text().split()
    log = lambda k, line: Path(f"{os.environ[k]}.{time.time_ns():020d}.{os.getpid()}").write_text(line)
    log("FAKE_RUN_LOG", " ".join(ids))
    if os.environ.get("FAKE_WHERE_LOG"):
        log("FAKE_WHERE_LOG", os.getcwd())
    pairs = lambda k: dict(x.split("=") for x in os.environ.get(k, "").split(",") if x)
    for i, sec in pairs("FAKE_SLEEP").items():
        if i in ids:
            time.sleep(float(sec))
    fail, seconds, load = os.environ.get("FAKE_FAIL", "").split(","), pairs("FAKE_SECONDS"), pairs("FAKE_LOAD")
    leak = os.environ.get("FAKE_LEAK", "").split(",")
    failed = lambda i: i in fail or (i in leak and len(ids) > 1)
    report = {i: {"result": "failed" if failed(i) else "passed", "seconds": float(seconds.get(i, 0.1)),
                  **({} if os.environ.get("FAKE_NO_LOAD") else {"load": {"cpu": float(load.get(i, 0)),
                                                                   "own": 1 - float(load.get(i, 0)), "disk": 0.0}})}
              for i in ids if i != os.environ.get("FAKE_DROP")}
    overhead = float(os.environ.get("FAKE_OVERHEAD") or 0)
    walls = {}
    for i, r in report.items():
        if i in groups:
            walls[groups[i]] = walls.get(groups[i], 0.0) + r["seconds"]
    if walls:
        report["_groups"] = {g: round(sec + overhead, 3) for g, sec in walls.items()}
    Path(sys.argv[3]).write_text(json.dumps(report))
"""


def unit(id: str, group: str | None = None, tags: tuple = ()) -> "tests_script.Test":
    return tests_script.Test(f"fake:{id}", "fake", "f.fake", frozenset(tags), group=group)


class SplitGroupsTests(unittest.TestCase):
    """A parallel run's parts get whole groups, weighted by their cost."""

    def test_whole_groups_in_one_part(self):
        tests = [unit("a", "g1"), unit("b", "g2"), unit("c", "g1"), unit("d", "g2")]
        parts = tests_script.split(tests, 2, lambda t: 1.0)
        where = {t.id: i for i, part in enumerate(parts) for t in part}
        self.assertEqual(where["fake:a"], where["fake:c"])
        self.assertEqual(where["fake:b"], where["fake:d"])
        self.assertNotEqual(where["fake:a"], where["fake:b"])
        self.assertEqual([t.id for t in parts[0]], ["fake:a", "fake:c"])  # the tests' order inside a part

    def test_a_heavy_group_is_not_split_to_balance(self):
        tests = [unit("a", "heavy"), unit("b", "heavy"), unit("c", "light")]
        parts = tests_script.split(tests, 2, lambda t: 100.0 if t.group == "heavy" else 1.0)
        self.assertEqual([[t.id for t in part] for part in parts],
                         [["fake:a", "fake:b"], ["fake:c"]])

    def test_parts_are_balanced_by_whole_group_time(self):
        # 10 | 6 + 5: the cheaper groups share a part instead of leaving the expensive one alone with a light one
        tests = [unit("a", "g10"), unit("b", "g6"), unit("c", "g5")]
        costs = {"fake:a": 10.0, "fake:b": 6.0, "fake:c": 5.0}
        parts = tests_script.split(tests, 2, lambda t: costs[t.id])
        self.assertEqual([[t.id for t in part] for part in parts],
                         [["fake:a"], ["fake:b", "fake:c"]])
        self.assertEqual(sum(costs[t.id] for t in parts[0]), 10.0)
        self.assertEqual(sum(costs[t.id] for t in parts[1]), 11.0)

    def test_each_test_without_a_group_is_its_own_group(self):
        self.assertEqual([len(u) for u in tests_script.group_units([unit("a"), unit("b")])], [1, 1])
        self.assertEqual([t.group_key for t in [unit("a")]], [("fake", "a")])  # no group: its id in its adapter

    def test_a_groups_last_wall_time_weighs_it_in_the_split(self):
        # the tests are tiny; the heavy group is the one whose last run took 10s of setUpClass
        tests = [unit("a", "slow"), unit("b", "g2"), unit("c", "g3")]
        parts = tests_script.split(tests, 2, lambda t: 0.01, lambda t: 10.0 if t.group == "slow" else 0.0)
        self.assertEqual([[t.id for t in part] for part in parts],
                         [["fake:a"], ["fake:b", "fake:c"]])


class GroupCostTests(unittest.TestCase):
    """The cost line: wall time, its tests' sum, and the ratio only when the sum is worth dividing."""

    def costs(self, run, tests=None, results=None) -> list[str]:
        tests = tests if tests is not None else [unit("a", "g1"), unit("b", "g1")]
        results = results if results is not None else {"fake:a": {"result": "passed", "seconds": 0.2},
                                                      "fake:b": {"result": "passed", "seconds": 0.3}}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            tests_script.print_group_costs(tests_script.group_costs(tests, results, run))
        return [line for line in out.getvalue().splitlines() if line.startswith("group ") and ": " in line]

    def test_the_wall_time_against_the_tests_time_is_printed(self):
        run = tests_script.Run(None, tests_script.LIMITS)
        run.group_seconds[("fake", "g1")] = 1.0
        self.assertIn("group g1: 1.0s wall, 0.5s tests, 2.0x", self.costs(run))

    def test_no_reported_wall_time_means_no_numbers(self):
        run = tests_script.Run(None, tests_script.LIMITS)  # the adapter reported no `_groups`
        self.assertEqual(self.costs(run), [])

    def test_a_fast_group_has_no_ratio_but_keeps_its_line(self):
        run = tests_script.Run(None, tests_script.LIMITS)
        run.group_seconds[("fake", "g1")] = 0.2
        results = {"fake:a": {"result": "passed", "seconds": 0.05},
                   "fake:b": {"result": "passed", "seconds": 0.05}}
        self.assertEqual(self.costs(run, results=results), ["group g1: 0.2s wall, 0.1s tests"])  # 0.1s: no 4x noise

    def test_a_missing_time_skips_the_ratio_not_the_line(self):
        run = tests_script.Run(None, tests_script.LIMITS)
        run.group_seconds[("fake", "g1")] = 0.4
        out = self.costs(run, [unit("a", "g1"), unit("b", "g1")],
                         {"fake:a": {"result": "passed", "seconds": 0.9}, "fake:b": {"result": "skipped"}})
        self.assertEqual(out, ["group g1: 0.4s wall, 0.9s tests"])  # 0.9 / 0.9 would have looked fine, and lied

    def test_two_adapters_with_one_group_name_carry_theirs(self):
        tests = [unit("a", "same"), tests_script.Test("dotnet:b", "dotnet", "B.cs", frozenset(), group="same")]
        run = tests_script.Run(None, tests_script.LIMITS)
        run.group_seconds.update({("fake", "same"): 0.6, ("dotnet", "same"): 0.7})
        results = {"fake:a": {"result": "passed", "seconds": 0.6}, "dotnet:b": {"result": "passed", "seconds": 0.7}}
        self.assertEqual(self.costs(run, tests, results),
                         ["group dotnet:same: 0.7s wall, 0.7s tests, 1.0x",
                          "group fake:same: 0.6s wall, 0.6s tests, 1.0x"])

    def test_a_non_finite_wall_time_is_not_a_number(self):
        run = tests_script.Run(None, tests_script.LIMITS)
        run.group_seconds[("fake", "g1")] = float("nan")
        self.assertEqual(self.costs(run), [])
        self.assertIsNone(tests_script.number(True))  # JSON true is not a time
        self.assertIsNone(tests_script.number(float("nan")))
        self.assertEqual(tests_script.number(2), 2.0)

    def test_the_group_record_carries_wall_and_sum(self):
        run = tests_script.Run(None, tests_script.LIMITS)
        run.group_seconds[("fake", "g1")] = 1.0
        tests = [unit("a", "g1"), unit("b", "g1")]
        results = {"fake:a": {"result": "passed", "seconds": 0.2}, "fake:b": {"result": "skipped"}}
        self.assertEqual(tests_script.group_costs(tests, results, run),
                         [("fake", "g1", 1.0, 0.2, False)])


class PickFillerTests(unittest.TestCase):
    """The filler's pick: lowest actuality first, a group's share, never fewer than 3."""

    def pick(self, tests, actuality, costs, window, seed=0):
        got = tests_script.pick_filler(tests, {f"fake:{k}": v for k, v in actuality.items()},
                                       lambda t: costs.get(t.local_id, 1.0), window, random.Random(seed))
        return [t.local_id for t in got]

    def test_lowest_actuality_first(self):
        tests = [unit("a"), unit("b"), unit("c"), unit("d")]
        self.assertEqual(self.pick(tests, {"a": 0.5, "b": 0.1, "c": 0.9, "d": 1.0}, {}, 3), ["b", "a", "c"])

    def test_its_group_gets_half_the_time_left_then_another_group(self):
        tests = [unit("x", "g"), unit("y", "g"), unit("z", "g"), unit("o", "h"), unit("p", "h")]
        actuality = {"x": 0.0, "y": 0.1, "z": 0.2, "o": 0.5, "p": 0.6}
        # window 12: g may take 6 (x, y); then h's lowest o; 3s left: z (no other group fits it)
        self.assertEqual(self.pick(tests, actuality, dict.fromkeys("xyzop", 3.0), 12), ["x", "y", "o", "z"])

    def test_a_test_that_does_not_fit_gives_way_to_one_that_does(self):
        tests = [unit("big"), unit("a"), unit("b"), unit("c")]
        got = self.pick(tests, {"big": 0.0, "a": 0.1, "b": 0.2, "c": 0.3}, {"big": 20.0}, 10)
        self.assertEqual(got, ["a", "b", "c"])

    def test_never_fewer_than_three(self):
        tests = [unit("a"), unit("b"), unit("c"), unit("d")]
        self.assertEqual(self.pick(tests, {"a": 0.4, "b": 0.3, "c": 0.2, "d": 0.1}, {}, 0), ["d", "c", "b"])
        self.assertEqual(sorted(self.pick(tests[:2], {}, {}, 0)), ["a", "b"])  # fewer in the pool: all of them

    def test_an_unusable_test_is_passed_over_and_only_reached_ones_are_asked(self):
        tests = [unit(f"t{i}") for i in range(10)]
        asked = []

        def usable(t):
            asked.append(t.local_id)
            return t.local_id != "t0"
        got = tests_script.pick_filler(tests, {f"fake:t{i}": i / 10 for i in range(10)}, lambda t: 1.0, 3,
                                       random.Random(0), usable)
        self.assertEqual([t.local_id for t in got], ["t1", "t2", "t3"])
        self.assertEqual(asked, ["t0", "t1", "t2", "t3"])  # once each, never the whole suite

    def test_one_group_alone_still_fills_the_window(self):
        tests = [unit(f"t{i}", "g") for i in range(6)]
        self.assertEqual(len(self.pick(tests, {}, {}, 4)), 4)

    def test_a_shuffle_keeps_each_group_together(self):
        tests = [unit("a", "g1"), unit("b", "g1"), unit("c", "g2"), unit("d", "g2"), unit("e")]
        orders = set()
        for seed in range(20):
            got = [t.local_id for t in tests_script.shuffled(tests, random.Random(seed))]
            self.assertEqual(sorted(got), list("abcde"))
            for members in ("ab", "cd"):
                at = sorted(got.index(m) for m in members)
                self.assertEqual(at[1] - at[0], 1, got)
            orders.add("".join(got))
        self.assertGreater(len(orders), 1)


class ActualityTests(unittest.TestCase):
    """The store's rules: a finished run sets 1, a merge takes the max, only a merge into dev decays."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.store = tests_script.Actuality(Path(tmp.name))

    def put(self, branch: str, values: dict[str, float]) -> None:
        data = self.store.read()
        data[branch] = {"tests": values, "ran": []}
        self.store.write(data)

    def test_a_merge_into_dev_takes_the_max_then_decays_what_did_not_run(self):
        self.store.finished("dev", ["a", "b", "c"])
        self.store.finished("task", ["a"])
        self.assertEqual(self.store.merged("task", "dev", 0.1, from_dev=False), 2)
        self.assertEqual(self.store.of("dev"), {"a": 1.0, "b": 0.9, "c": 0.9})
        self.assertEqual(self.store.merged("other", "dev", 0.2, from_dev=False), 3)  # conflicts: 0.2
        self.assertEqual(self.store.of("dev"), {"a": 0.8, "b": 0.7, "c": 0.7})
        for i in range(5):
            self.store.merged(f"other{i}", "dev", 0.2, from_dev=False)
        self.assertEqual(self.store.of("dev"), {"a": 0.0, "b": 0.0, "c": 0.0})  # floor 0

    def test_the_merge_takes_the_higher_value_of_each_side(self):
        self.put("dev", {"a": 0.6, "b": 0.9})
        self.put("chain", {"a": 0.9, "b": 0.2})
        self.store.merged("chain", "dev", None, from_dev=False)  # no decay: the max alone
        self.assertEqual(self.store.of("dev"), {"a": 0.9, "b": 0.9})

    def test_the_same_merge_again_changes_nothing(self):
        self.store.finished("dev", ["a", "b"])
        self.store.finished("task", ["a"])
        self.assertEqual(self.store.merged("task", "dev", 0.1, from_dev=False, tip="c1"), 1)
        self.assertIsNone(self.store.merged("task", "dev", 0.2, from_dev=False, tip="c1"))  # a retry
        self.assertIsNone(self.store.merged("task", "dev", 0.1, from_dev=False))  # its tip unknown now (deleted)
        self.assertEqual(self.store.of("dev"), {"a": 1.0, "b": 0.9})
        self.assertEqual(self.store.of("task"), {})  # handed over: only the mark is left
        self.assertEqual(self.store.merged("task", "dev", 0.1, from_dev=False, tip="c2"), 2)  # a new tip: a merge
        self.store.finished("task", ["b"])  # a run after the merge: a new PR
        self.assertEqual(self.store.merged("task", "dev", 0.1, from_dev=False, tip="c2"), 1)
        self.assertEqual(self.store.of("dev"), {"a": 0.8, "b": 1.0})

    def test_a_retry_is_known_after_a_merge_elsewhere(self):
        self.store.finished("dev", ["a", "b"])
        self.store.finished("task", ["a"])
        self.assertEqual(self.store.merged("task", "dev", 0.1, from_dev=False, tip="c1"), 1)
        self.store.merged("task", "chain", None, from_dev=False, tip="c1")
        self.assertIsNone(self.store.merged("task", "dev", 0.1, from_dev=False, tip="c1"))  # a retry: a mark each
        self.assertEqual(self.store.of("dev"), {"a": 1.0, "b": 0.9})

    def test_a_merge_elsewhere_carries_runs_and_never_decays(self):
        self.store.finished("dev", ["a", "b"])
        self.store.finished("task", ["a"])
        self.assertEqual(self.store.merged("task", "chain", None, from_dev=False), 0)
        self.store.merged("dev", "chain", None, from_dev=True)  # values from dev, not its runs
        self.assertEqual(self.store.of("chain"), {"a": 1.0, "b": 1.0})
        self.store.merged("chain", "dev", 0.1, from_dev=False)
        self.assertEqual(self.store.of("dev"), {"a": 1.0, "b": 0.9})  # b came from dev, did not run in the chain

    def test_branches_do_not_see_each_other_until_merged(self):
        self.store.finished("a", ["x"])
        self.store.finished("b", ["y"])
        self.assertEqual(self.store.of("a"), {"x": 1.0})
        self.assertEqual(self.store.of("b"), {"y": 1.0})
        self.assertEqual(self.store.of("dev"), {})
        self.store.merged("a", "b", None, from_dev=False)
        self.assertEqual(self.store.of("b"), {"x": 1.0, "y": 1.0})
        self.assertEqual(self.store.of("dev"), {})

    def test_a_broken_file_reads_as_empty(self):
        self.store.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(self.store.of("dev"), {})
        self.store.path.write_text(json.dumps({"dev": {"tests": {"a": "x", "b": 2, "c": 0.5}, "ran": "no"}}),
                                   encoding="utf-8")
        self.assertEqual(self.store.of("dev"), {"b": 1.0, "c": 0.5})


def git_out(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def logged(path: Path) -> list[str]:
    """The lines the fake adapter logged to `path`, a file per call, in time order."""
    return [f.read_text() for f in sorted(path.parent.glob(path.name + ".*"))]


def configure(repo: Path) -> None:
    for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
        git(repo, "config", k, v)


class TestsBundleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """One installed, committed project; each test clones it (installing and committing echo takes seconds)."""
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        cls.template = Path(tmp.name)
        git(cls.template, "init", "-q", "-b", "main")
        configure(cls.template)
        install(SOURCE, cls.template, ["tests"])
        adapters = cls.template / "_echo/scripts/test-adapters"
        adapters.mkdir()
        (adapters / "fake.py").write_text(FAKE_ADAPTER, encoding="utf-8")
        (cls.template / "base.fake").write_text("b1\n", encoding="utf-8")
        git(cls.template, "add", "-A")
        git(cls.template, "commit", "-q", "-m", "echo")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.origin = self.tmp / "origin.git"
        self.repo = self.tmp / "repo"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.template), str(self.origin)], check=True)
        subprocess.run(["git", "clone", "-q", "-c", "core.autocrlf=false", str(self.origin), str(self.repo)],
                       check=True)
        configure(self.repo)
        for rel in (".git/hooks", ".git/info"):  # not cloned: echo's hook stubs and local excludes
            shutil.copytree(self.template / rel, self.repo / rel, dirs_exist_ok=True)
        if (self.template / "_echo/base.json").exists():  # generated, ignored
            shutil.copy(self.template / "_echo/base.json", self.repo / "_echo/base.json")
        self.runs = self.tmp / "runs.log"
        (self.tmp / "fake_gh.py").write_text(FAKE_GH, encoding="utf-8")

    def echo(self, *args: str, **env) -> subprocess.CompletedProcess:
        outer = {k: v for k, v in os.environ.items() if not k.startswith("ECHO_")}  # e.g. the runner's ECHO_PR_BASE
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
        return logged(self.runs)

    def test_runs_once_per_code_exclusive_alone(self):
        self.commit("more.fake", "t1\nt2 exclusive\nt3 exclusive cpu-high\n")
        r = self.run_tests("run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran(), ["b1 t1", "t2", "t3"])
        self.assertNotIn("group costs", r.stdout)  # the adapter reports no group times: no numbers, no error
        self.assertIn("fake:t1  fast (0.10s, median of 1)  []  group t1  passed, 1 run",
                      self.run_tests("list").stdout)  # without a group, the id is the group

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
        self.assertIn("fake:t1  fast (0.10s, median of 2)  []  group t1  passed, 2 runs", self.run_tests("list").stdout)

    def test_failed_and_missing_are_not_proven(self):
        self.commit("more.fake", "t1\nt2\n")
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

    def test_list_says_the_last_run_and_its_commit(self):
        self.commit("more.fake", "t1\n")
        self.assertEqual(self.run_tests("run", "--id", "fake:t1").returncode, 0)
        self.commit("code.txt")
        self.assertEqual(self.run_tests("run", "--id", "fake:t1").returncode, 0)
        records = [json.loads(line) for line in (self.repo / ".git/echo-tests/runs.jsonl").read_text().splitlines()]
        last = [r for r in records if r.get("test") == "fake:t1"][-1]
        got = json.loads(self.run_tests("list", "--json", "--id", "fake:t1").stdout)[0]
        self.assertEqual((got["last_run"], got["last_commit"], got["last_result"], got["last_filler"]),
                         (last["at"], last["commit"], "passed", False))
        self.assertIn(f"last {last['at']} (passed) at {last['commit'][:10]}", self.run_tests("list").stdout)
        never = json.loads(self.run_tests("list", "--json", "--id", "fake:b1").stdout)[0]
        self.assertEqual((never["last_run"], never["last_commit"], never["last_result"], never["last_filler"]),
                         (None, None, None, False))

    def test_a_journal_of_other_record_kinds_does_not_break_the_run(self):
        journal = self.repo / ".git/echo-tests/runs.jsonl"
        journal.parent.mkdir(parents=True, exist_ok=True)
        journal.write_text(json.dumps({"adapter": "python", "group": "tests.X", "commit": "0", "wall": 1,
                                       "tests": 0.5}) + "\n{not json\n", encoding="utf-8")
        r = self.run_tests("run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran()[-1], "b1")

    def test_uncommitted_changes_are_not_recorded(self):
        self.write("wip.txt", "x\n")
        r = self.run_tests("run")
        self.assertIn("not recorded: uncommitted changes (wip.txt)", r.stdout)
        self.assertIn("fake:b1  new (no time yet)  []  group b1  never, 0 runs", self.run_tests("list").stdout)
        self.write("notes.md", "x\n")
        (self.repo / "wip.txt").unlink()
        self.run_tests("run")
        self.assertIn("fake:b1  fast (0.10s, median of 1)  []  group b1  passed, 1 run",
                      self.run_tests("list").stdout)

    def test_selection_by_tags_and_measured_speed(self):
        self.commit("more.fake", "t1 cpu-high\nt2 gpu-mid perf\n")
        listed = lambda *a: [l.split()[0] for l in self.run_tests("list", *a).stdout.splitlines()[:-1]]  # noqa: E731
        self.assertEqual(listed("--tag", "fast"), [])  # new: no speed yet
        self.assertEqual(listed("--not", "very-slow"), [])  # new: selects as very-slow until its first run
        r = self.run_tests("run", FAKE_SECONDS="t1=10")  # new: the very-slow limit; this run gives the speed
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("new test fake:t1: slow (10.00s, median of 1)", r.stdout)
        self.assertEqual(listed("--tag", "cpu-low"), ["fake:b1", "fake:t2"])
        self.assertEqual(listed("--tag", "perf"), ["fake:t2"])
        self.assertEqual(listed("--tag", "slow"), ["fake:t1"])
        self.assertEqual(listed("--not", "fast", "--not", "perf"), ["fake:t1"])
        got = json.loads(self.run_tests("list", "--json", "--id", "fake:t1").stdout)
        self.assertEqual({k: got[0][k] for k in ("speed", "median", "measured", "state", "tags")},
                         {"speed": "slow", "median": 10.0, "measured": 1, "state": "passed", "tags": ["cpu-high"]})

    def test_a_test_over_its_speed_limit_fails(self):
        self.commit("more.fake", "t1\nt2\n")
        self.assertEqual(self.run_tests("run", FAKE_SECONDS="t2=3").returncode, 0)  # measured: t1 fast, t2 medium
        self.commit("code.txt")
        r = self.run_tests("run", FAKE_SECONDS="t1=6,t2=2")  # fast t1 over medium's 5s; the median keeps it fast
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("too-slow: fake:t1 (6.0s > 5s)", r.stdout)
        self.assertIn("make the test (or the code it runs) faster", r.stdout)
        self.assertNotIn("fake:t2", r.stdout)
        self.assertIn("fake:t1: too-slow", self.run_tests("check").stdout)

    def test_the_limit_grows_with_the_load(self):
        self.commit("more.fake", "t1\nt2\n")
        self.assertEqual(self.run_tests("run").returncode, 0)  # measured: fast
        self.commit("code.txt")
        r = self.run_tests("run", FAKE_SECONDS="t1=9.5,t2=10.5", FAKE_LOAD="t1=0.5,t2=0.5")  # too-slow over 5s
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("passed only under load: fake:t1 (9.5s <= 5s x2 = 10.0s; load cpu 50%, disk 0%)", r.stdout)
        self.assertIn("too-slow: fake:t2 (10.5s > 5s x2 = 10.0s; load cpu 50%, disk 0%)", r.stdout)
        runs = [json.loads(l) for l in (self.repo / ".git/echo-tests/runs.jsonl").read_text().splitlines()]
        t1 = next(x for x in runs if x["test"] == "fake:t1" and x["seconds"] == 9.5)
        self.assertEqual((t1["result"], t1["load"], t1["multiplier"]),
                         ("passed", {"cpu": 0.5, "own": 0.5, "disk": 0.0}, 2.0))

        (self.repo / "_echo/config.json").write_text(json.dumps({"tests": {"load_cap": 1}}), encoding="utf-8")
        self.commit("more.fake", "t1\nt2\nt3\n")  # new: the very-slow limit
        r = self.run_tests("run", "--id", "fake:t3", FAKE_SECONDS="t3=160", FAKE_LOAD="t3=0.5")
        self.assertIn("too-slow: fake:t3 (160.0s > 150s)", r.stdout)  # load_cap 1: no scaling

        r = self.run_tests("run", "--force", "--id", "fake:t1", FAKE_NO_LOAD="1")
        self.assertIn("limits unscaled for 1 test(s): adapter fake reports no load per test", r.stdout)

    def test_over_budget_the_run_is_killed(self):
        self.commit("more.fake", "t1\n")
        start = time.monotonic()
        r = self.run_tests("run", "--budget", "2", FAKE_SLEEP="t1=60")
        self.assertLess(time.monotonic() - start, 40)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("over budget: the run took longer than 2s and was killed", r.stdout)
        self.assertIn("timeout: fake:t1", r.stdout)
        self.assertIn("fake:t1  new (no time yet)  []  group t1  never, 0 runs",
                      self.run_tests("list").stdout)  # not a run

    def test_selection_by_id(self):
        self.commit("more.fake", "t1\nt2\n")
        self.assertEqual(self.run_tests("run", "--id", "fake:t2").returncode, 0)
        self.assertEqual(self.ran(), ["t2"])
        r = self.run_tests("run", "--id", "fake:nope")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no such tests: fake:nope", r.stderr)

    def test_a_long_run_borrows_free_slots(self):
        install(SOURCE, self.repo, ["slots"])
        (self.repo / "_echo/config.json").write_text(json.dumps({"slots": 2}), encoding="utf-8")
        self.commit("more.fake", "".join(f"t{i}\n" for i in range(6)))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "slots")
        self.assertEqual(self.echo("run", "slots", "init").returncode, 0)
        self.assertEqual(self.echo("run", "slots", "reserve", "busy").returncode, 0)  # one slot is taken
        where = self.tmp / "where.log"
        r = self.run_tests("run", FAKE_WHERE_LOG=str(where))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("running in parallel: this folder and 1 slot(s)", r.stdout)
        self.assertEqual(sorted(" ".join(self.ran()).split()), sorted(["b1"] + [f"t{i}" for i in range(6)]))
        self.assertEqual(len({Path(l).resolve() for l in logged(where)}), 2)
        status = self.echo("run", "slots", "status").stdout
        self.assertNotIn("tests-", status)  # the borrowed slot is free again
        self.assertIn("busy", status)

    def test_groups_are_never_split_and_their_cost_is_printed(self):
        install(SOURCE, self.repo, ["slots"])
        (self.repo / "_echo/config.json").write_text(json.dumps({"slots": 3}), encoding="utf-8")
        self.commit("more.fake", "t1\nt2\nt3\nt4\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "groups")
        self.assertEqual(self.echo("run", "slots", "init").returncode, 0)
        groups = "t1=g1,t2=g1,t3=g2,t4=g2"
        r = self.run_tests("run", FAKE_GROUPS=groups, FAKE_SECONDS="t1=0.3,t2=0.3,t3=0.3,t4=0.3",
                           FAKE_OVERHEAD="0.6")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("running in parallel: this folder and", r.stdout)
        calls = self.ran()
        for members in ({"t1", "t2"}, {"t3", "t4"}):
            parts = [i for i, line in enumerate(calls) if members & set(line.split())]
            self.assertEqual(len(parts), 1, calls)  # the whole group ran in one call, in one folder
        # two 0.3s tests and 0.6s of preparation: 1.2s wall against 0.6s of tests
        self.assertIn("group g1: 1.2s wall, 0.6s tests, 2.0x", r.stdout)
        self.assertIn("group g2: 1.2s wall, 0.6s tests, 2.0x", r.stdout)
        # the numbers outlive the run: a group record in the journal, and the group in the machine form of list
        records = [json.loads(l) for l in (self.repo / ".git/echo-tests/runs.jsonl").read_text().splitlines()]
        recorded = {x["group"]: x for x in records if not x.get("test")}
        self.assertEqual(set(recorded), {"g1", "g2"})
        self.assertEqual((recorded["g1"]["adapter"], recorded["g1"]["wall"], recorded["g1"]["tests"]),
                         ("fake", 1.2, 0.6))
        got = json.loads(self.run_tests("list", "--json", FAKE_GROUPS=groups).stdout)
        self.assertEqual({t["id"]: t["group"] for t in got},
                         {"fake:b1": "b1", "fake:t1": "g1", "fake:t2": "g1",
                          "fake:t3": "g2", "fake:t4": "g2"})
        self.assertIn("group g1  passed, 1 run", self.run_tests("list", FAKE_GROUPS=groups).stdout)

    def test_an_exclusive_test_keeps_its_group_whole(self):
        # without parallel parts, the call order is fixed; the exclusive member drags its whole group to the
        # exclusive pass, where it runs in one call and prints one cost line
        (self.repo / "_echo/config.json").write_text(json.dumps({"tests": {"parallel": 0}}), encoding="utf-8")
        self.commit("more.fake", "t1\nt2 exclusive\n")
        r = self.run_tests("run", FAKE_GROUPS="t1=g1,t2=g1", FAKE_OVERHEAD="0.6")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran(), ["b1", "t1 t2"])  # the shared part first, then the exclusive group, whole
        self.assertEqual([l for l in r.stdout.splitlines() if l.startswith("group ") and ": " in l],
                         ["group g1: 0.8s wall, 0.2s tests"])

    def test_unclassified_tests_block_commit_and_run(self):
        r = self.commit("bad.fake", "t1 fast cpu-high cpu-low\n")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("fake:t1 (bad.fake): several cpu levels: cpu-low, cpu-high; speed tag fast: speed is measured",
                      r.stderr + r.stdout)
        r = self.run_tests("run")
        self.assertEqual(r.returncode, 1)
        self.assertIn("tag them first", r.stderr)
        self.assertEqual(self.ran(), [])
        self.assertEqual(self.commit("bad.fake", "t1 cpu-high\n").returncode, 0)

    def test_a_speed_tag_in_a_source_is_ignored_and_reported(self):
        self.write("wip.fake", "t2 slow\n")  # not committed: the pre-commit lint refuses it
        self.assertIn("fake:t2  new (no time yet)  []  group t2  never, 0 runs  actuality 0 on main  "
                      "UNCLASSIFIED: speed tag slow",
                      self.run_tests("list").stdout)
        self.assertEqual(self.run_tests("list", "--tag", "slow").stdout.splitlines(), ["0 tests"])
        r = self.run_tests("lint")
        self.assertEqual(r.returncode, 1)
        self.assertIn("fake:t2 (wip.fake): speed tag slow: speed is measured from the test's runs", r.stdout)
        r = self.run_tests("run", "--id", "fake:t2")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("new test fake:t2: fast", r.stdout)

    def test_a_slower_median_moves_the_test_and_makes_a_task(self):
        install(SOURCE, self.repo, ["tasks"])
        tiers = {t: {"agent": "claude", "model": "m"} for t in ("junior", "middle", "senior")}
        (self.repo / "_echo/config.json").write_text(json.dumps({"tiers": tiers}), encoding="utf-8")
        self.write("more.fake", "t1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "tasks")
        self.assertEqual(self.run_tests("run").returncode, 0)  # fast: 0.1s
        self.commit("a.txt")
        r = self.run_tests("run", FAKE_SECONDS="t1=2")  # within medium's 5s: no red; the median of 0.1s, 2s: fast
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("slower:", r.stdout)  # one slow outlier does not move it
        self.assertIn("fake:t1  fast (0.10s, median of 2)", self.run_tests("list").stdout)  # the lower middle
        self.commit("b.txt")
        r = self.run_tests("run", FAKE_SECONDS="t1=2")  # the median of 0.1s, 2s, 2s: medium
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        head = out(self.repo, "rev-parse", "HEAD").strip()
        self.assertIn("slower: fake:t1 moved from fast to medium (2.00s, median of 3); draft task #1: make test "
                      "fake:t1 faster", r.stdout)
        task = json.loads(self.echo("run", "tasks", "show", "1", "--json").stdout)
        self.assertEqual((task["status"], task["fields"]["tier"]), ("draft", "middle"))
        description = next(x["text"] for x in task["sections"] if x["name"] == "description")
        self.assertIn(f"moved from fast to medium at commit {head}", description)
        self.assertIn("fake:t1  medium (2.00s, median of 3)", self.run_tests("list").stdout)
        for name in ("c.txt", "d.txt", "e.txt"):  # 20s three times: the median goes to very-slow
            self.commit(name)
            r = self.run_tests("run", FAKE_SECONDS="t1=20")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("slower: fake:t1 moved from medium to very-slow (20.00s, median of 5); draft task #1: make "
                      "test fake:t1 faster (already open)\n", r.stdout)
        made = json.loads(self.echo("run", "tasks", "list", "--json").stdout)
        self.assertEqual([t["title"] for t in made], ["make test fake:t1 faster"])  # one draft, not two

    def test_measured_very_slow_runs_only_as_the_task_own_tests(self):
        self.assertEqual(self.echo("run", "pr", "start", "t1").returncode, 0)
        self.commit("task.fake", "n1\n")

        def listed(*args: str, **env) -> list[str]:
            return [l.split()[0] for l in self.run_tests("list", *args, **env).stdout.splitlines()[:-1]]
        self.assertEqual(listed("--not", "very-slow"), [])  # no runs yet: every test new, so very-slow
        self.assertEqual(listed("--task", ECHO_TESTS_NOT="very-slow"), ["fake:n1"])  # but its own task runs it
        r = self.run_tests("run", "--task", FAKE_SECONDS="n1=20")  # new: the very-slow limit; measured very-slow
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("new test fake:n1: very-slow (20.00s, median of 1)", r.stdout)
        self.assertEqual(listed("--task"), ["fake:n1"])  # the task's own tests: every speed
        self.assertEqual(listed(ECHO_TESTS_NOT="very-slow"), [])  # every other run skips it (b1: still new)
        self.assertEqual(listed("--not", "slow", "--not", "very-slow"), [])

    def test_unmeasured_tests_a_selection_hides_are_said_and_measured_on_demand(self):
        self.commit("more.fake", "t1\n")  # a fresh clone: no runs, every test new
        r = self.run_tests("check", "--not", "very-slow")
        self.assertIn("2 unmeasured test(s) not selected (very-slow until their first run, e.g. fake:b1): "
                      "`python _echo/echo.py run tests run --unmeasured` measures them", r.stdout)  # never silent
        self.assertIn("unmeasured test(s) not selected", self.run_tests("run", "--not", "very-slow").stdout)
        r = self.run_tests("run", "--unmeasured", "--not", "very-slow")  # a speed selection does not hide them
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran()[-1], "b1 t1")
        r = self.run_tests("check", "--not", "very-slow")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("unmeasured", r.stdout)

    def test_check_lists_the_tests_that_moved_on_the_branch(self):
        self.assertEqual(self.echo("run", "pr", "start", "t1").returncode, 0)
        self.commit("task.fake", "n1\n")
        self.assertEqual(self.run_tests("run", "--task").returncode, 0)  # fast: 0.1s
        for name in ("a.txt", "b.txt"):  # 2s twice: the median of 0.1s, 2s, 2s is medium
            self.commit(name)
            r = self.run_tests("run", "--task", FAKE_SECONDS="n1=2")
        self.assertIn("slower: fake:n1 moved from fast to medium", r.stdout)
        self.assertRegex(self.run_tests("check").stdout, r"tests that became slower on this branch .*\n"
                         r"  fake:n1: fast -> medium at [0-9a-f]{10}")

    def actuality(self, *args: str) -> dict[str, float]:
        return {t["id"]: t["actuality"] for t in json.loads(self.run_tests("list", "--json", *args).stdout)}

    def test_actuality_per_branch_and_merges(self):
        self.commit("more.fake", "t1\nt2\n")
        r = self.run_tests("run")  # on main, the dev branch here
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("actuality set on main: 3 test(s)", r.stdout)
        self.assertEqual(self.actuality(), {"fake:b1": 1.0, "fake:t1": 1.0, "fake:t2": 1.0})
        git(self.repo, "checkout", "-q", "-b", "feat")
        self.commit("code.txt")
        self.assertEqual(self.run_tests("run", "--id", "fake:t1").returncode, 0)
        r = self.run_tests("run", "--id", "fake:t2", "--budget", "1", FAKE_SLEEP="t2=60")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(self.actuality("--branch", "feat"), {"fake:b1": 0, "fake:t1": 1.0, "fake:t2": 0})  # killed
        self.assertIn("passed, 2 runs  actuality 1 on feat", self.run_tests("list", "--branch", "feat").stdout)
        # passed on this code, so not run again: as good as a run on the branch it is set on
        r = self.run_tests("run", "--id", "fake:t1", "--branch", "named")
        self.assertIn("1 test(s) already passed on this code", r.stdout)
        self.assertIn("actuality set on named: 1 test(s)", r.stdout)
        self.assertEqual(self.actuality("--branch", "named"), {"fake:b1": 0, "fake:t1": 1.0, "fake:t2": 0})

        r = self.run_tests("merged", "feat", "--into", "chain")
        self.assertIn("(not the dev branch: nothing decays)", r.stdout)
        self.assertEqual(self.actuality("--branch", "chain"), {"fake:b1": 0, "fake:t1": 1.0, "fake:t2": 0})
        r = self.run_tests("merged", "chain", "--into", "origin/main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("main took the highest actuality of each test from chain; 2 test(s) not run in chain lost 0.1",
                      r.stdout)  # t1 ran in feat, merged into the chain: it ran in the chain's PR
        self.assertEqual(self.actuality(), {"fake:b1": 0.9, "fake:t1": 1.0, "fake:t2": 0.9})
        r = self.run_tests("merged", "chain", "--into", "main", "--conflicts")  # a retry
        self.assertIn("chain was already merged into main: nothing changes", r.stdout)
        self.assertEqual(self.actuality(), {"fake:b1": 0.9, "fake:t1": 1.0, "fake:t2": 0.9})
        self.run_tests("merged", "other", "--into", "main", "--conflicts")
        self.assertEqual(self.actuality(), {"fake:b1": 0.7, "fake:t1": 0.8, "fake:t2": 0.7})

    def test_the_filler_fills_the_time_left_and_never_turns_the_run_red(self):
        install(SOURCE, self.repo, ["tasks"])
        tiers = {t: {"agent": "claude", "model": "m"} for t in ("junior", "middle", "senior")}
        (self.repo / "_echo/config.json").write_text(json.dumps({"tiers": tiers}), encoding="utf-8")
        self.write("more.fake", "t1\nt2\nt3\nt4\nslow1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "tasks")
        self.assertEqual(self.run_tests("run", FAKE_SECONDS="slow1=20").returncode, 0)  # measured; slow1 very-slow
        self.commit("code.txt")  # new code: nothing passed on it yet
        r = self.run_tests("run", "--id", "fake:b1", "--fill")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--fill fills the time --budget leaves", r.stderr)
        head = git_out(self.repo, "rev-parse", "HEAD")
        r = self.run_tests("run", "--id", "fake:b1", "--budget", "60", "--fill", "--seed", "7",
                           FAKE_FAIL="t3", FAKE_LEAK="t2", FAKE_SECONDS="t4=9")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # failures in the filler: never red
        self.assertIn(f"filler at {head}: 4 test(s), lowest actuality on main first, shuffled (seed 7)", r.stdout)
        self.assertRegex(r.stdout, f"filler failed: fake:t3 at {head}; draft task #\\d+: fix test fake:t3\n")
        self.assertRegex(r.stdout, f"filler order-dependent: fake:t2 at {head}; draft task #\\d+: test fake:t2 "
                                   "leaks state\n")
        self.assertIn(f"filler too-slow: fake:t4 at {head}", r.stdout)
        drafts = {t["title"]: t for t in json.loads(self.echo("run", "tasks", "list", "--json").stdout)}
        self.assertEqual(set(drafts), {"fix test fake:t3", "test fake:t2 leaks state"})
        self.assertEqual({t["status"] for t in drafts.values()}, {"draft"})
        calls = self.ran()
        upto = calls[2].split()[:calls[2].split().index("t2") + 1]
        leaks = self.description(drafts["test fake:t2 leaks state"]["id"])
        self.assertIn(f"failed at commit {head} in the filler's shuffled order", leaks)
        self.assertIn(f"The order of adapter fake up to it: {' '.join(upto)}. ", leaks)
        self.assertIn("_echo/scripts/test-adapters/fake.py run IDS REPORT", leaks)
        fix = self.description(drafts["fix test fake:t3"]["id"])
        self.assertIn("run again alone right after, it failed too", fix)
        self.assertIn("run tests run --id fake:t3 --force", fix)
        self.assertIn("stale, 2 runs (1 filler)  actuality 1 on main  last",
                      self.run_tests("list", "--id", "fake:t1").stdout)
        got = json.loads(self.run_tests("list", "--json", "--id", "fake:t1").stdout)[0]
        self.assertEqual((got["last_result"], got["last_filler"]), ("passed", True))
        self.assertIn("(passed, filler)", self.run_tests("list", "--id", "fake:t1").stdout)
        # a filler record proves nothing and fails nothing: check reads the tests as if the filler never ran
        self.assertIn("fake:t3: stale", self.run_tests("check", "--id", "fake:t3").stdout)
        self.assertEqual(self.run_tests("check", "--id", "fake:b1").returncode, 0)
        self.assertEqual(calls[1], "b1")
        self.assertEqual(sorted(calls[2].split()), ["t1", "t2", "t3", "t4"])  # never the very-slow one
        self.assertEqual(sorted(calls[3:]), ["t2", "t3"])  # each failure again, alone
        self.assertEqual(self.actuality(), {"fake:b1": 1.0, "fake:t1": 1.0, "fake:t2": 1.0, "fake:t3": 1.0,
                                            "fake:t4": 1.0, "fake:slow1": 1.0})
        # the same seed, the same order; a failure again: its open draft, no second one
        self.commit("code2.txt")
        head = git_out(self.repo, "rev-parse", "HEAD")
        r = self.run_tests("run", "--id", "fake:b1", "--budget", "60", "--fill", "--seed", "7", FAKE_FAIL="t3")
        self.assertEqual(self.ran()[-2], calls[2])
        self.assertIn(f"filler failed: fake:t3 at {head}; draft task #{drafts['fix test fake:t3']['id']}: fix test "
                      "fake:t3 (already open)\n", r.stdout)
        self.assertEqual(len(json.loads(self.echo("run", "tasks", "list", "--json").stdout)), 2)

    def description(self, task: int) -> str:
        body = json.loads(self.echo("run", "tasks", "show", str(task), "--json").stdout)
        return next(x["text"] for x in body["sections"] if x["name"] == "description")

    def test_the_filler_runs_after_a_green_pass_and_keeps_the_runs_nots(self):
        self.commit("more.fake", "t1\nt2\nt3\nslow1\n")
        self.assertEqual(self.run_tests("run", FAKE_SECONDS="slow1=10").returncode, 0)  # slow1: slow
        self.commit("code.txt")
        r = self.run_tests("run", "--id", "fake:b1", "--budget", "60", "--fill", FAKE_FAIL="b1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("filler skipped: the selected tests did not pass", r.stdout)
        self.assertEqual(self.ran()[-1], "b1")  # nothing after the red pass
        r = self.run_tests("run", "--id", "fake:b1", "--budget", "1", "--fill", FAKE_SLEEP="b1=60")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("filler skipped: the budget is spent", r.stdout)
        self.assertEqual(self.ran()[-1], "b1")  # nothing after the killed pass
        self.write("wip.txt", "x\n")
        r = self.run_tests("run", "--id", "fake:b1", "--budget", "60", "--fill")
        self.assertIn("filler skipped: uncommitted changes", r.stdout)
        self.assertEqual(self.ran()[-1], "b1")
        (self.repo / "wip.txt").unlink()
        r = self.run_tests("run", "--id", "fake:b1", "--budget", "60", "--fill", "--not", "slow")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(self.ran()[-1].split()), ["t1", "t2", "t3"])  # never slow1: the run said --not slow

    def test_a_filler_test_the_window_kills_is_not_recorded(self):
        self.commit("more.fake", "t1\nt2\nt3\n")
        self.assertEqual(self.run_tests("run").returncode, 0)
        self.run_tests("merged", "other", "--into", "main")  # every test 0.9 on main
        self.commit("code.txt")
        journal = self.repo / ".git/echo-tests/runs.jsonl"
        before = journal.read_text(encoding="utf-8")
        r = self.run_tests("run", "--id", "fake:b1", "--budget", "4", "--fill", FAKE_SLEEP="t1=60")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # the selected b1 passed; the filler never turns it red
        for t in ("t1", "t2", "t3"):  # one call for the filler: the sleep holds back its whole report
            self.assertIn(f"filler killed by the window, not recorded: fake:{t}", r.stdout)
        recorded = journal.read_text(encoding="utf-8")[len(before):]
        self.assertEqual([json.loads(l)["test"] for l in recorded.splitlines() if '"test"' in l], ["fake:b1"])
        self.assertEqual(self.actuality(), {"fake:b1": 1.0, "fake:t1": 0.9, "fake:t2": 0.9, "fake:t3": 0.9})

    def test_pr_needs_the_task_tests(self):
        self.assertEqual(self.echo("run", "pr", "start", "t1").returncode, 0)
        self.commit("task.fake", "n1\n")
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
