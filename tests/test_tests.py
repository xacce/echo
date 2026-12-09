import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from echo_lib.install import install
from tests.helpers import git, tags
from tests.test_slots import FAKE_GH, out

SOURCE = Path(__file__).resolve().parent.parent
SCRIPT = SOURCE / "bundles/tests/files/scripts/tests.py"
spec = importlib.util.spec_from_file_location("tests_script", SCRIPT)
tests_script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tests_script)

# Tests are lines `ID TAG ...` in *.fake files; FAKE_FAIL fails ids, FAKE_DROP leaves one out of the report,
# FAKE_SECONDS=id=N,... reports those times, FAKE_SLEEP=id=N,... sleeps that long on them. FAKE_GROUPS=id=group,...
# makes each test's group and reports every group's wall time plus FAKE_OVERHEAD. The run log gets the ids of each
# call and the folder it ran in.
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
    report = {i: {"result": "failed" if i in fail else "passed", "seconds": float(seconds.get(i, 0.1))}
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


def unit(id: str, group: str, tags: tuple = ("fast",)) -> "tests_script.Test":
    return tests_script.Test(f"fake:{id}", "fake", "f.fake", frozenset(tags), group)


@tags("fast")
class SplitGroupsTests(unittest.TestCase):
    """A parallel run's parts get whole groups, weighted by their cost."""

    def test_whole_groups_in_one_part(self):
        tests = [unit("a", "g1"), unit("b", "g2"), unit("c", "g1"), unit("d", "g2")]
        parts = tests_script.split(tests, 2, lambda t: 1.0)
        where = {t.id: i for i, part in enumerate(parts) for t in part}
        self.assertEqual((where["fake:a"], where["fake:c"]), (where["fake:b"], where["fake:d"]))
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
        self.assertEqual([len(u) for u in tests_script.group_units([unit("a", "fake:a"), unit("b", "fake:b")])],
                         [1, 1])


@tags("fast")
class GroupCostTests(unittest.TestCase):
    """The cost line: wall time against the sum of the group's tests' times."""

    def costs(self, run) -> list[str]:
        tests = [unit("a", "g1"), unit("b", "g1")]
        results = {"fake:a": {"result": "passed", "seconds": 0.2},
                   "fake:b": {"result": "passed", "seconds": 0.3}}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            tests_script.print_group_costs(tests, results, run)
        return out.getvalue().splitlines()

    def test_the_wall_time_against_the_tests_time_is_printed(self):
        run = tests_script.Run(None, tests_script.LIMITS)
        run.group_seconds[("fake", "g1")] = 1.0
        self.assertIn("group g1: 1.0s wall, 0.5s tests, 2.0x", self.costs(run))

    def test_no_reported_wall_time_means_no_numbers(self):
        run = tests_script.Run(None, tests_script.LIMITS)  # the adapter reported no `_groups`
        self.assertEqual(self.costs(run), [])

    def test_no_test_times_has_no_ratio(self):
        run = tests_script.Run(None, tests_script.LIMITS)
        run.group_seconds[("fake", "g1")] = 0.4
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            tests_script.print_group_costs([unit("a", "g1")], {"fake:a": {"result": "skipped"}}, run)
        self.assertIn("group g1: 0.4s wall, 0.0s tests, -", out.getvalue().splitlines())


class TestsBundleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.origin = self.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
            git(self.repo, "config", k, v)
        self.runs = self.tmp / "runs.log"
        install(SOURCE, self.repo, ["tests"])
        adapters = self.repo / "_echo/scripts/test-adapters"
        adapters.mkdir()
        (adapters / "fake.py").write_text(FAKE_ADAPTER, encoding="utf-8")
        (self.tmp / "fake_gh.py").write_text(FAKE_GH, encoding="utf-8")
        self.write("base.fake", "b1 fast\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "echo")
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "push", "-q", "-u", "origin", "main")
        git(self.repo, "remote", "set-head", "origin", "main")

    def echo(self, *args: str, **env) -> subprocess.CompletedProcess:
        e = {**os.environ, "ECHO_GH": str(self.tmp / "fake_gh.py"), "FAKE_GH_LOG": str(self.tmp / "gh.log"),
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
        self.assertNotIn("group costs", r.stdout)  # the adapter reports no group times: no numbers, no error
        self.assertIn("fake:t1  [fast]", self.run_tests("list").stdout)  # without a group, the id is the group
        self.assertIn("group fake:t1", self.run_tests("list").stdout)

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
        self.commit("more.fake", "".join(f"t{i} very-slow\n" for i in range(6)))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "slots")
        self.assertEqual(self.echo("run", "slots", "init").returncode, 0)
        self.assertEqual(self.echo("run", "slots", "reserve", "busy").returncode, 0)  # one slot is taken
        where = self.tmp / "where.log"
        r = self.run_tests("run", FAKE_WHERE_LOG=str(where))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("running in parallel: this folder and 1 slot(s)", r.stdout)
        self.assertEqual(sorted(" ".join(self.ran()).split()), sorted(["b1"] + [f"t{i}" for i in range(6)]))
        self.assertEqual(len({Path(l).resolve() for l in where.read_text().splitlines()}), 2)
        status = self.echo("run", "slots", "status").stdout
        self.assertNotIn("tests-", status)  # the borrowed slot is free again
        self.assertIn("busy", status)

    @tags("slow")
    def test_groups_are_never_split_and_their_cost_is_printed(self):
        install(SOURCE, self.repo, ["slots"])
        (self.repo / "_echo/config.json").write_text(json.dumps({"slots": 3}), encoding="utf-8")
        self.commit("more.fake", "t1 very-slow\nt2 very-slow\nt3 very-slow\nt4 very-slow\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "groups")
        self.assertEqual(self.echo("run", "slots", "init").returncode, 0)
        r = self.run_tests("run", FAKE_GROUPS="t1=g1,t2=g1,t3=g2,t4=g2", FAKE_OVERHEAD="0.3")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("running in parallel: this folder and", r.stdout)
        calls = self.ran()
        for members in ({"t1", "t2"}, {"t3", "t4"}):
            parts = [i for i, line in enumerate(calls) if members & set(line.split())]
            self.assertEqual(len(parts), 1, calls)  # the whole group ran in one call, in one folder
        # a group with two 0.1s tests and 0.3s of preparation: 0.5s wall against 0.2s of tests
        self.assertIn("group g1: 0.5s wall, 0.2s tests, 2.5x", r.stdout)
        self.assertIn("group g2: 0.5s wall, 0.2s tests, 2.5x", r.stdout)
        listed = self.run_tests("list", FAKE_GROUPS="t1=g1,t2=g1,t3=g2,t4=g2").stdout
        self.assertIn("fake:t1  [very-slow]  passed, 1 run  group g1", listed)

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
