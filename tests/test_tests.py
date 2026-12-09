import importlib.util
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
spec = importlib.util.spec_from_file_location("tests_script", SOURCE / "bundles/tests/files/scripts/tests.py")
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)

# Tests are lines `ID TAG ...` in *.fake files; FAKE_FAIL fails ids, FAKE_DROP leaves one out of the report,
# FAKE_SECONDS=id=N,... reports those times, FAKE_SLEEP=id=N,... sleeps that long on them. A `group=G` word puts the
# test into the group G; FAKE_GROUP_SECONDS=G=N,... reports N as the wall time of G. The run log gets the ids of each
# call and the folder it ran in.
FAKE_ADAPTER = """import json, os, subprocess, sys, time
from pathlib import Path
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
    report = {i: {"result": "failed" if i in fail else "passed", "seconds": float(seconds.get(i, 0.1)),
                  **({"group_seconds": float(walls[group_of[i]])} if group_of.get(i) in walls else {})}
              for i in ids if i != os.environ.get("FAKE_DROP")}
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
        results = {"fake:a": {"result": "passed", "seconds": 1.0, "group_seconds": 5.0},
                   "fake:b": {"result": "failed", "seconds": 0.5, "group_seconds": 5.0},
                   "fake:c": {"result": "passed", "seconds": 0.2},  # no wall time reported: no cost
                   "fake:d": {"result": "passed", "seconds": 0.2, "group_seconds": 0.3}}
        costs = {c["group"]: c for c in script.group_costs(results, tests)}
        self.assertEqual(costs["fake:G"], {"group": "fake:G", "wall": 5.0, "tests": 1.5, "count": 2})
        self.assertEqual(costs["fake:d"]["count"], 1)
        self.assertNotIn("fake:H", costs)
        self.assertEqual(script.cost_line(costs["fake:G"]), "fake:G: 5.0s wall, 1.5s in its 2 tests, 3.5s overhead")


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
        listed = self.run_tests("list").stdout
        self.assertIn("fake:t1  [fast]  group G  never, 0 runs", listed)
        self.assertIn("fake:t4  [fast]  never, 0 runs", listed)  # no group: its own
        self.assertEqual(self.run_tests("groups").returncode, 0)  # no numbers yet: no error
        r = self.run_tests("run", FAKE_GROUP_SECONDS="G=4,H=0.5", FAKE_SECONDS="t1=0.5,t2=0.5,t3=0.1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("fake:G: 4.0s wall, 1.0s in its 2 tests, 3.0s overhead", r.stdout)
        self.assertNotIn("fake:H", r.stdout)  # under a second of wall time: not worth a line
        shown = self.run_tests("groups", "--id", "fake:t2", "--id", "fake:t3").stdout.splitlines()
        self.assertEqual(shown, ["fake:G: 4.0s wall, 1.0s in its 2 tests, 3.0s overhead",
                                 "fake:H: 0.5s wall, 0.1s in its 1 test, 0.4s overhead"])
        only = self.run_tests("groups", "--id", "fake:t3").stdout  # only the groups of the selected tests
        self.assertNotIn("fake:G", only)
        none = self.run_tests("groups", "--id", "fake:t4")  # its adapter gave no group time: nothing, no error
        self.assertEqual((none.returncode, none.stdout), (0, ""))
        self.run_tests("run", "--force", "--id", "fake:t1", FAKE_GROUP_SECONDS="G=1", FAKE_SECONDS="t1=0.3")
        self.assertIn("fake:G: 1.0s wall, 0.3s in its 1 test", self.run_tests("groups", "--id", "fake:t1").stdout)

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
