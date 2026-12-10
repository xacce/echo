import json
import os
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

# Tests are lines `ID TAG ...` in *.fake files; FAKE_FAIL fails ids, FAKE_DROP leaves one out of the report,
# FAKE_SECONDS=id=N,... reports those times, FAKE_SLEEP=id=N,... sleeps that long on them, FAKE_LOAD=id=U,...
# reports that CPU load by others over them, the test using the rest of the cores (else an idle machine;
# FAKE_NO_LOAD: no load at all). The run log gets the ids of each call and the folder it ran in: a file per call
# (calls in parallel folders appending to one file clobber each other on Windows), read back in time order.
FAKE_ADAPTER = """import json, os, subprocess, sys, time
from pathlib import Path
files = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.fake"],
                       capture_output=True, text=True).stdout.split()
if sys.argv[1] == "list":
    items = []
    for f in files:
        for line in Path(f).read_text().splitlines():
            if line.strip():
                tid, *tags = line.split()
                items.append({"id": tid, "file": f, "tags": tags})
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
    report = {i: {"result": "failed" if i in fail else "passed", "seconds": float(seconds.get(i, 0.1)),
                  **({} if os.environ.get("FAKE_NO_LOAD") else {"load": {"cpu": float(load.get(i, 0)),
                                                                   "own": 1 - float(load.get(i, 0)), "disk": 0.0}})}
              for i in ids if i != os.environ.get("FAKE_DROP")}
    Path(sys.argv[3]).write_text(json.dumps(report))
"""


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
        self.assertIn("fake:t1  fast (0.10s, median of 2)  []  passed, 2 runs", self.run_tests("list").stdout)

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

    def test_uncommitted_changes_are_not_recorded(self):
        self.write("wip.txt", "x\n")
        r = self.run_tests("run")
        self.assertIn("not recorded: uncommitted changes (wip.txt)", r.stdout)
        self.assertIn("fake:b1  new (no time yet)  []  never, 0 runs", self.run_tests("list").stdout)
        self.write("notes.md", "x\n")
        (self.repo / "wip.txt").unlink()
        self.run_tests("run")
        self.assertIn("fake:b1  fast (0.10s, median of 1)  []  passed, 1 run", self.run_tests("list").stdout)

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
        self.assertIn("fake:t1  new (no time yet)  []  never, 0 runs", self.run_tests("list").stdout)  # not a run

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
        self.assertIn("fake:t2  new (no time yet)  []  never, 0 runs  UNCLASSIFIED: speed tag slow",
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
        self.assertEqual(task["status"], "draft")
        description = next(x["text"] for x in task["sections"] if x["name"] == "description")
        self.assertIn(f"moved from fast to medium at commit {head}", description)
        self.assertIn("fake:t1  medium (2.00s, median of 3)", self.run_tests("list").stdout)
        for name in ("c.txt", "d.txt", "e.txt"):  # 20s three times: the median goes to very-slow
            self.commit(name)
            r = self.run_tests("run", FAKE_SECONDS="t1=20")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("slower: fake:t1 moved from medium to very-slow (20.00s, median of 5); task #1 is already "
                      "there", r.stdout)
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

    def test_pr_needs_the_task_tests(self):
        self.assertEqual(self.echo("run", "pr", "start", "t1").returncode, 0)
        self.commit("task.fake", "n1\n")
        r = self.echo("run", "pr", "open", "--title", "F")
        self.assertEqual(r.returncode, 1)
        self.assertIn("fake:n1: never", r.stderr)
        self.assertIn("run tests run --task", r.stderr)
        self.assertNotIn("fake:b1", r.stderr)

    def test_task_tests_compare_against_the_dev_branch(self):
        self.commit("_echo/config.json", '{"branches": {"dev": "develop"}}')
        git(self.repo, "switch", "-q", "-c", "develop")
        self.commit("dev-only.fake", "d1\n")
        git(self.repo, "push", "-q", "origin", "develop")
        git(self.repo, "switch", "-q", "main")
        r = self.echo("run", "pr", "start", "t1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.commit("task.fake", "n1\n")
        listed = lambda *args: [l.split()[0] for l in self.run_tests("list", *args).stdout.splitlines()[:-1]]
        self.assertIn("fake:d1", listed())  # on the dev branch, not on this task's branch
        self.assertEqual(listed("--task"), ["fake:n1"])  # so --task compares with dev, not main

        self.assertEqual(self.run_tests("run", "--task").returncode, 0)
        self.assertEqual(self.ran(), ["n1"])
        r = self.echo("run", "pr", "open", "--title", "F")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("refs/heads/task/t1", out(self.origin, "ls-remote", "--heads", "."))

    def test_task_refuses_a_base_it_cannot_resolve(self):
        self.commit("_echo/config.json", '{"branches": {"dev": "-x"}}')
        r = self.run_tests("list", "--task")
        self.assertEqual(r.returncode, 1)
        self.assertIn("tests: _echo/config.json: branches.dev must be a branch name", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_task_names_a_missing_dev_branch_instead_of_passing_empty(self):
        self.commit("_echo/config.json", '{"branches": {"dev": "develop"}}')
        r = self.run_tests("list", "--task")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the dev branch 'develop' (`branches.dev` in _echo/config.json) is not on origin", r.stderr)
        self.assertNotIn("Traceback", r.stderr)


if __name__ == "__main__":
    unittest.main()
