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
from tests.helpers import git
from tests.test_slots import FAKE_GH, out

SOURCE = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("tests_script", SOURCE / "bundles/tests/files/scripts/tests.py")
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)

# Tests are lines `ID TAG ...` in *.fake files; FAKE_FAIL fails ids, FAKE_FAIL_SHARED fails ids only in a call with
# other tests (a test whose result depends on the order), FAKE_DROP leaves one out of the report,
# FAKE_SECONDS=id=N,... reports those times, FAKE_SLEEP=id=N,... sleeps that long on them, FAKE_LOAD=id=U,...
# reports that CPU load by others over them, the test using the rest of the cores (else an idle machine;
# FAKE_NO_LOAD: no load at all). The run log gets the ids of each call and the folder it ran in: a file per call
# (calls in parallel folders appending to one file clobber each other on Windows), read back in time order.
# A `group=G` word puts the test into the group G; FAKE_GROUP_SECONDS=G=N,... reports N as the wall time of G
# in each call that ran it. The report says the ids ran in their order ("$ordered").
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
    log = lambda k, line: Path(f"{os.environ[k]}.{time.time_ns():020d}.{os.getpid()}").write_text(line)
    log("FAKE_RUN_LOG", " ".join(ids))
    if os.environ.get("FAKE_WHERE_LOG"):
        log("FAKE_WHERE_LOG", os.getcwd())
    pairs = lambda k: dict(x.split("=") for x in os.environ.get(k, "").split(",") if x)
    for i, sec in pairs("FAKE_SLEEP").items():
        if i in ids:
            time.sleep(float(sec))
    fail, seconds, load = os.environ.get("FAKE_FAIL", "").split(","), pairs("FAKE_SECONDS"), pairs("FAKE_LOAD")
    fail += os.environ.get("FAKE_FAIL_SHARED", "").split(",") if len(ids) > 1 else []
    group_of = {}
    for f in files:
        for line in Path(f).read_text().splitlines():
            tid, *words = line.split() or [""]
            group_of[tid] = next((w[6:] for w in words if w.startswith("group=")), None)
    walls = pairs("FAKE_GROUP_SECONDS")
    report = {i: {"result": "failed" if i in fail else "passed", "seconds": float(seconds.get(i, 0.1)),
                  **({} if os.environ.get("FAKE_NO_LOAD") else {"load": {"cpu": float(load.get(i, 0)),
                                                                   "own": 1 - float(load.get(i, 0)), "disk": 0.0}})}
              for i in ids if i != os.environ.get("FAKE_DROP")}
    report["$ordered"] = True
    ran = {group_of.get(i) for i in ids} & set(walls)
    if ran:
        report["$groups"] = {g: {"seconds": float(walls[g])} for g in ran}
    Path(sys.argv[3]).write_text(json.dumps(report))
"""


def git_status(repo: Path) -> str:
    """The tracked files' changes, staged or not."""
    return subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=no"],
                          capture_output=True, text=True).stdout.strip()


def make(tid: str, group: str = "") -> "script.Test":
    return script.Test(f"fake:{tid}", "fake", "f.fake", frozenset(), script.Speed("fast", 0.1, 5), group)


# An adapter's source: `list` prints LISTING, `run` writes REPORT, both Python expressions (a contract test sets one
# of them wrong on purpose).
GOOD_LIST = 'json.dumps([{"id": "d", "file": "base.fake"}])'
GOOD_REPORT = 'json.dumps({"d": {"result": "passed", "seconds": 0.1}})'


def adapter_source(listing: str, report: str = GOOD_REPORT) -> str:
    return ("import json, sys\n"
            "from pathlib import Path\n"
            "if sys.argv[1] == \"list\":\n"
            f"    print({listing})\n"
            "else:\n"
            f"    Path(sys.argv[3]).write_text({report})\n")


def adapter_printing(text: str) -> str:
    """An adapter whose `list` writes TEXT as it is: JSON, or exactly what is not JSON."""
    return f"import sys\nsys.stdout.write({text!r})\n"


class AdapterCheckTests(unittest.TestCase):
    def adapter_in(self, name: str, source: str) -> Path:
        """A fixture repo with one project adapter; `check` points ROOT at it."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "echo-adapters").mkdir()
        (root / f"echo-adapters/{name}.py").write_text(source, encoding="utf-8")
        return root

    def check(self, root: Path, name: str, **patches) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.multiple(script, ROOT=root, ADAPTERS=root / "_echo/scripts/test-adapters", **patches), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = script.cmd_adapter_check(name)
        return rc, out.getvalue(), err.getvalue()

    def test_a_list_that_never_answers_is_named(self):
        """`adapter check` is bounded: the command whose job is a broken adapter may not hang on it."""
        root = self.adapter_in("slow", "import time\ntime.sleep(30)\n")
        rc, _, err = self.check(root, "slow", LIST_TIMEOUT=0.5)
        self.assertEqual(rc, 1)
        self.assertIn("list: no answer in 0.5s", err)

    def test_a_child_that_holds_the_pipes_is_killed_with_the_bound(self):
        """The child an adapter starts (dotnet's MSBuild) holds the pipes: reading them first is no bound at all."""
        root = self.adapter_in("holder", "import subprocess, sys, time\n"
                                         "from pathlib import Path\n"
                                         "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                                         "Path('child.pid').write_text(str(child.pid))\n"
                                         "time.sleep(60)\n")
        started = time.monotonic()
        rc, _, err = self.check(root, "holder", LIST_TIMEOUT=0.5)
        took = time.monotonic() - started
        self.assertEqual(rc, 1)
        self.assertIn("list: no answer in 0.5s", err)
        self.assertLess(took, 10.0)  # not the child's 60s
        pid = int((root / "child.pid").read_text(encoding="utf-8"))
        self.assertFalse(alive_within(pid, 5.0), f"the child {pid} outlived the bound")

    def test_a_run_that_never_answers_is_named(self):
        root = self.adapter_in("slowrun", "import json, sys, time\n"
                                          "if sys.argv[1] == 'list':\n"
                                          "    print(json.dumps([{'id': 'a', 'file': 'a.py'}]))\n"
                                          "else:\n"
                                          "    time.sleep(30)\n")
        (root / "a.py").write_text("", encoding="utf-8")
        rc, _, err = self.check(root, "slowrun", check_bound=lambda: 0.5)
        self.assertEqual(rc, 1)
        self.assertIn("run a: no report in 0.5s", err)

    def test_the_one_test_gets_the_very_slow_limit_plus_a_minute(self):
        with mock.patch.object(script, "settings", lambda: {"limits": {"very-slow": 200}}):
            self.assertEqual(script.check_bound(), 260.0)
        with mock.patch.object(script, "settings", lambda: {}):
            self.assertEqual(script.check_bound(), script.LIMITS["very-slow"] + 60.0)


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


class AdapterFoldersTests(unittest.TestCase):
    def test_a_bad_tests_adapters_setting_is_an_error(self):
        with mock.patch.object(script, "settings", lambda: {"adapters": 5}):
            with self.assertRaises(script.TestsError) as e:
                script.project_adapters()
        self.assertIn("tests.adapters", str(e.exception))

    def test_a_folder_inside_echo_is_refused(self):
        """The first thing a migrating project tries: "I keep my adapters where they were". There is no way out of
        _echo - a file there is refused as echo's - so the setting itself is refused."""
        with mock.patch.multiple(script, ROOT=Path("C:/repo"), ECHO=Path("C:/repo/_echo"),
                                 settings=lambda: {"adapters": "_echo/scripts/test-adapters"}):
            with self.assertRaises(script.TestsError) as e:
                script.project_adapters()
        self.assertIn("points into _echo (_echo/scripts/test-adapters)", str(e.exception))
        self.assertIn("live outside it", str(e.exception))

    def test_a_call_runs_the_tests_own_adapter_file(self):
        """`Run.call` builds the script from the test's path, not its adapter's name: in a borrowed slot a project's
        adapter is under echo-adapters/, where echo's own folder is not."""
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder / "echo-adapters").mkdir()
            (folder / "echo-adapters/own.py").write_text(
                "import json, sys\nfrom pathlib import Path\n"
                "ids = Path(sys.argv[2]).read_text().split()\n"
                "Path(sys.argv[3]).write_text(json.dumps({i: {\"result\": \"passed\", \"seconds\": 0.1} for i in ids}))\n",
                encoding="utf-8")
            t = script.Test("own:o1", "own", "f.own", frozenset(), path="echo-adapters/own.py")
            results, _ = script.Run(None, script.LIMITS).call(folder, "own", [t])
        self.assertEqual(results[t.id]["result"], "passed")


class GroupTests(unittest.TestCase):
    def test_a_test_without_a_group_is_its_own(self):
        self.assertEqual(make("a").group_id, "fake:a")
        self.assertEqual(make("a", "G").group_id, "fake:G")
        other = script.Test("other:a", "other", "f", frozenset(), group="G")
        self.assertNotEqual(make("a", "G").group_id, other.group_id)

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
        alone = script.Test("fake:x", "fake", "f.fake", frozenset({"exclusive"}), group="G")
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
        big = script.Test("fake:big", "fake", "f.fake", frozenset(), script.Speed("very-slow", 100.0, 5),
                          "G")  # 150s: its group dominates
        small = [make(f"s{i}") for i in range(5)]  # 1.5s each
        script.execute([big, *small], runs, run, clean=True)
        self.assertEqual(asked, [1])  # one more part holds all the small ones; four slots would only wait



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
        adapters = cls.template / "echo-adapters"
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

    def test_records_of_other_versions_in_the_journal_are_skipped(self):
        """The journal is shared by the clone's worktrees: another branch's tests.py may write other records."""
        self.assertEqual(self.run_tests("run").returncode, 0)
        journal = self.repo / ".git/echo-tests/runs.jsonl"
        with journal.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"adapter": "fake", "group": "g", "commit": "0" * 40, "wall": 1.2, "tests": 1.1}) + "\n")
            f.write('{"test": "fake:b1", "comm\n')
        r = self.run_tests("check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("fake:b1  fast", self.run_tests("list").stdout)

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

    def test_a_journal_line_that_is_no_test_run_is_skipped(self):
        self.assertEqual(self.run_tests("run").returncode, 0)
        journal = self.repo / ".git/echo-tests/runs.jsonl"
        with journal.open("a", encoding="utf-8") as f:  # what another echo version (a worktree of this clone) wrote
            f.write(json.dumps({"adapter": "fake", "group": "g", "commit": "x", "wall": 1.0, "tests": 0.5}) + "\n")
            f.write("[]\n")
            f.write("not json\n")
        listed = self.run_tests("list")
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        self.assertIn("fake:b1  fast (0.10s, median of 1)  []  passed, 1 run", listed.stdout)
        self.assertEqual(self.run_tests("check").returncode, 0)

    def test_over_budget_the_run_is_killed(self):
        self.commit("more.fake", "t1\n")
        start = time.monotonic()
        r = self.run_tests("run", "--budget", "2", FAKE_SLEEP="t1=60")
        self.assertLess(time.monotonic() - start, 40)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("over budget: the run took longer than 2s and was killed", r.stdout)
        self.assertIn("timeout: fake:t1", r.stdout)
        self.assertIn("fake:t1  new (no time yet)  []  never, 0 runs", self.run_tests("list").stdout)  # not a run
        self.assertFalse((self.repo / ".git/echo-tests/actuality.json").exists())  # killed: actuality untouched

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
        self.commit("more.fake", "".join(f"t{i} group={'AB'[i // 3]}\n" for i in range(6)))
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
        self.assertEqual(len({Path(l).resolve() for l in logged(where)}), 2)
        status = self.echo("run", "slots", "status").stdout
        self.assertNotIn("tests-", status)  # the borrowed slot is free again
        self.assertIn("busy", status)

    def test_the_cost_of_a_group_is_printed_and_kept(self):
        self.commit("more.fake", "t1 group=G\nt2 group=G\nt3 group=H\nt4\n")
        self.assertIn("fake:t1  new (no time yet)  []  group G  never, 0 runs", self.run_tests("list").stdout)
        rows = {t["id"]: t for t in json.loads(self.run_tests("list", "--json").stdout)}
        self.assertEqual([(rows[i]["group"], rows[i]["group_size"]) for i in ("fake:t1", "fake:t3", "fake:t4")],
                         [("fake:G", 2), ("fake:H", 1), ("fake:t4", 1)])  # a test without a group: its own
        self.assertIsNone(rows["fake:t1"]["last"])
        none = self.run_tests("groups")  # nothing known yet: no numbers, no error
        self.assertEqual((none.returncode, none.stdout), (0, ""))
        r = self.run_tests("run", FAKE_GROUP_SECONDS="G=4,H=0.5", FAKE_SECONDS="t1=0.5,t2=0.5,t3=0.1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("fake:G: 4.0s wall, 1.0s in its 2 tests, 3.0s overhead", r.stdout)
        self.assertNotIn("fake:H", r.stdout)  # prepared in under a second: not worth a line
        last = {t["id"]: t for t in json.loads(self.run_tests("list", "--json").stdout)}["fake:t3"]["last"]  # the list's JSON, which Studio shows: the last run and its commit
        self.assertEqual((last["result"], last["commit"], last["seconds"] is not None, bool(last["at"])),
                         ("passed", out(self.repo, "rev-parse", "HEAD").strip(), True, True))
        shown = self.run_tests("groups", "--id", "fake:t2", "--id", "fake:t4").stdout  # t4: no group, no time
        self.assertEqual(shown.splitlines(), ["fake:G: 4.0s wall, 1.0s in its 2 tests, 3.0s overhead"])
        self.assertIn("fake:H: 0.5s wall", self.run_tests("groups", "--id", "fake:t3", "--all").stdout)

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
        self.assertIn("fake:t2  new (no time yet)  []  never, 0 runs, actuality 0 on main  UNCLASSIFIED: speed tag slow",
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
        git(self.repo, "add", "more.fake")  # not -A: the tasks bundle's own area file is not an agent's to commit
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

        self.assertEqual(self.run_tests("run", "--task").returncode, 0)
        self.assertEqual(self.ran(), ["n1"])
        r = self.echo("run", "pr", "open", "--title", "F")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("refs/heads/task/t1", out(self.origin, "ls-remote", "--heads", "."))

    def actuality(self, values: dict[str, float], branch: str = "main") -> None:
        path = self.repo / ".git/echo-tests/actuality.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        data[branch] = {"tests": {f"fake:{k}": v for k, v in values.items()}}
        path.write_text(json.dumps(data), encoding="utf-8")

    def actual(self, branch: str = "main") -> dict[str, float]:
        got = json.loads((self.repo / ".git/echo-tests/actuality.json").read_text(encoding="utf-8"))
        return {k[5:]: v for k, v in got.get(branch, {}).get("tests", {}).items()}

    def test_the_filler_runs_the_lowest_actuality_and_is_never_red(self):
        self.commit("more.fake", "t1\nt2\nt3\nt4\nt5\n")
        measured = {f"t{i}": 4.0 for i in range(2, 6)} | {"b1": 4.0}  # 4s each: in 10s two fit, a third must run
        self.assertEqual(self.run_tests("run", FAKE_SECONDS=",".join(f"{k}={v}" for k, v in measured.items()))
                         .returncode, 0)
        self.assertEqual(self.run_tests("run", "--fill").returncode, 2)  # no budget: nothing to fill
        self.commit("code.txt")
        self.actuality({"b1": 1.0, "t2": 0.2, "t3": 0.1, "t4": 0.9, "t5": 0.3})
        r = self.run_tests("run", "--id", "fake:t1", "--budget", "10", "--fill", FAKE_FAIL="t3", FAKE_FAIL_SHARED="t2")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # the selected t1 passed; the filler never counts
        self.assertEqual(self.ran()[-4], "t1")
        self.assertEqual(sorted(self.ran()[-3].split()), ["t2", "t3", "t5"])  # the three lowest, shuffled
        self.assertEqual(sorted(self.ran()[-2:]), ["t2", "t3"])  # the failed ones again, each alone
        head = out(self.repo, "rev-parse", "HEAD")
        section = r.stdout[r.stdout.index(f"filler at {head}: "):].splitlines()
        self.assertEqual(section[0], f"filler at {head}: 3 ran, 2 to fix (never red)")
        self.assertEqual(sorted(section[1:]), ["  failed: fake:t3",
                                               "  order-dependent: fake:t2 (failed in the shuffled order, passed alone)"])
        self.assertEqual(self.actual(), {"b1": 1.0, "t1": 1.0, "t2": 1.0, "t3": 1.0, "t4": 0.9, "t5": 1.0})

    def test_a_filler_test_the_window_kills_keeps_its_actuality(self):
        self.commit("more.fake", "t1\nt2\nt3\nt4\n")
        self.assertEqual(self.run_tests("run", FAKE_SECONDS="b1=10,t2=1,t3=1,t4=1").returncode, 0)  # b1 never fits
        self.commit("code.txt")
        self.actuality({"t1": 1.0, "b1": 1.0, "t2": 0.5, "t3": 0.4, "t4": 0.3})
        r = self.run_tests("run", "--id", "fake:t1", "--budget", "5", "--fill", FAKE_SLEEP="t4=60")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # killed by the window: not over the budget
        self.assertIn(": 0 ran, 3 not run: the window ended (actuality kept) (never red)", r.stdout)
        self.assertEqual(self.actual(), {"t1": 1.0, "b1": 1.0, "t2": 0.5, "t3": 0.4, "t4": 0.3})
        self.assertIn("fake:t4  fast (1.00s, median of 1)  []  stale", self.run_tests("list").stdout)

    def test_actuality_per_branch_and_merges(self):
        self.commit("more.fake", "t1\nt2\n")
        git(self.repo, "checkout", "-q", "-b", "task/1")
        self.assertEqual(self.run_tests("run", "--id", "fake:t1", FAKE_FAIL="t1").returncode, 1)  # failed: finished
        listed = self.run_tests("list", "--branch", "task/1").stdout
        self.assertIn("fake:t1  new (no time yet)  []  failed, 1 run, actuality 1 on task/1", listed)
        self.assertIn("fake:t2  new (no time yet)  []  never, 0 runs, actuality 0 on task/1", listed)
        self.assertIn("fake:t1  new (no time yet)  []  failed, 1 run, actuality 0 on main", self.run_tests("list").stdout)

        r = self.run_tests("merged", "task/9", "--into", "main")  # a typo: no branch, no runs
        self.assertEqual(r.returncode, 1)
        self.assertIn("no branch task/9", r.stderr)
        git(self.repo, "branch", "chain")
        r = self.run_tests("merged", "task/1", "--into", "chain")
        self.assertIn("task/1 merged into chain: 1 test(s) run on it handed in", r.stdout)
        self.assertIn("(no decay: not the dev branch)", r.stdout)
        self.actuality({"t2": 0.8, "b1": 0.05}, branch="main")
        r = self.run_tests("merged", "chain", "--into", "main", "--conflicts")
        self.assertIn("2 test(s) that did not run on chain lost 0.2", r.stdout)
        got = json.loads(self.run_tests("list", "--json").stdout)
        self.assertEqual({t["id"]: t["actuality"] for t in got}, {"fake:b1": 0.0, "fake:t1": 1.0, "fake:t2": 0.6})
        self.run_tests("merged", "chain", "--into", "main")  # its runs were handed in: now everything decays
        self.assertEqual(self.actual(), {"t1": 0.9, "t2": 0.5, "b1": 0.0})

    def test_no_decay_hands_in_a_side_branch_s_runs_and_takes_nothing(self):
        self.commit("more.fake", "t1\nt2\n")
        git(self.repo, "checkout", "-q", "-b", "refresh/1")  # a tests refresh: runs on a branch of its own, no code
        self.assertEqual(self.run_tests("run", "--id", "fake:t1").returncode, 0)
        git(self.repo, "checkout", "-q", "main")
        self.actuality({"t2": 0.8, "b1": 0.05}, branch="main")
        r = self.run_tests("merged", "refresh/1", "--into", "main", "--no-decay")
        self.assertIn("refresh/1 merged into main: 1 test(s) run on it handed in", r.stdout)
        self.assertIn("(no decay: --no-decay)", r.stdout)
        self.assertEqual(self.actual(), {"t1": 1.0, "t2": 0.8, "b1": 0.05})  # t2 and b1 lost nothing

    def test_a_refresh_run_raises_what_it_ran_on_dev_and_never_picks_very_slow(self):
        """The commands of a tests-refresh task: on a branch of its own at dev's head, `run --task --fill` (nothing is
        the branch's own, so only the filler runs), then `merged --no-decay`."""
        self.commit("more.fake", "t1\nt2\nt3\n")
        seconds = "t1=1,t2=1,t3=20,b1=1"  # t3: measured very-slow by its first run
        self.assertEqual(self.run_tests("run", FAKE_SECONDS=seconds).returncode, 0)
        self.commit("code.txt")
        git(self.repo, "checkout", "-q", "-b", "refresh/1")
        self.actuality({"t1": 0.1, "t2": 0.2, "t3": 0.0, "b1": 0.9})
        before = len(self.ran())
        r = self.run_tests("run", "--task", "--budget", "20", "--fill", FAKE_SECONDS=seconds, ECHO_PR_BASE="main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        head = out(self.repo, "rev-parse", "HEAD")
        self.assertIn(f"filler at {head}: 3 ran, all passed (never red)", r.stdout)
        self.assertEqual(sorted(" ".join(self.ran()[before:]).split()), ["b1", "t1", "t2"])  # t3: very-slow, never
        git(self.repo, "checkout", "-q", "main")
        r = self.run_tests("merged", "refresh/1", "--into", "main", "--no-decay")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.actual(), {"t1": 1.0, "t2": 1.0, "b1": 1.0, "t3": 0.0})  # what it ran is up, nothing lost

    def project_adapter(self, name: str, text: str = FAKE_ADAPTER, folder: str = "echo-adapters") -> Path:
        d = self.repo / folder
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{name}.py").write_text(text, encoding="utf-8")
        return d / f"{name}.py"

    def own_adapter(self) -> Path:
        """`echo-adapters/own.py`: echo's fake adapter over `*.own` files, so its tests are its own; committed."""
        path = self.project_adapter("own", FAKE_ADAPTER.replace("*.fake", "*.own"))
        self.write("own.own", "o1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "own adapter")
        return path

    def test_a_projects_own_adapter_is_found_and_its_tests_listed(self):
        self.own_adapter()
        self.assertIn("own:o1  new (no time yet)", self.run_tests("list").stdout)
        r = self.run_tests("run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran(), ["b1", "o1"])  # one call per adapter: echo's fake and the project's own

    def test_install_and_bundle_upgrade_leave_the_projects_adapters_alone(self):
        path = self.own_adapter()
        before = path.read_text(encoding="utf-8")
        before_names = sorted(p.name for p in path.parent.iterdir())
        for args in (("install", "."), ("bundle", "upgrade")):
            r = self.echo(*args)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(path.read_text(encoding="utf-8"), before)
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), before_names)

    def test_the_tests_adapters_setting_moves_the_folder(self):
        self.project_adapter("mine", folder="tools/testrunners")
        (self.repo / "_echo/config.json").write_text(json.dumps({"tests": {"adapters": "tools/testrunners"}}),
                                                     encoding="utf-8")
        self.write("mine.fake", "m1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "own adapter folder")
        r = self.run_tests("run", "--id", "mine:m1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran(), ["m1"])

    def test_a_name_in_both_folders_is_an_error_naming_both(self):
        r = self.echo("bundle", "install", "tests-python")  # echo's own python adapter
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.project_adapter("python", "print('[]')")
        r = self.run_tests("list")
        self.assertEqual(r.returncode, 1)
        self.assertIn("adapter python: _echo/scripts/test-adapters/python.py and echo-adapters/python.py", r.stderr)
        self.assertIn("a name belongs to echo", r.stderr)

    def test_a_hand_written_adapter_in_echos_folder_is_refused(self):
        """Nothing removes it: echo says so before it collides with a bundle's adapter of the same name."""
        d = self.repo / "_echo/scripts/test-adapters"
        d.mkdir(parents=True)
        (d / "mine.py").write_text("print('[]')\n", encoding="utf-8")
        r = self.run_tests("list")
        self.assertEqual(r.returncode, 1)
        self.assertIn("adapter mine: _echo/scripts/test-adapters/mine.py is not echo's (no bundle wrote it)", r.stderr)
        self.assertIn("move it to echo-adapters/mine.py - nothing removes the old copy for you", r.stderr)

    def test_a_helper_in_the_project_folder_is_no_adapter(self):
        self.project_adapter("_lib", "def shared():\n    return 1\n")
        r = self.run_tests("list")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("_lib", r.stdout)

    def test_a_helper_in_echos_folder_is_no_adapter_either(self):
        d = self.repo / "_echo/scripts/test-adapters"
        d.mkdir(parents=True)
        (d / "_helper.py").write_text("def shared():\n    return 1\n", encoding="utf-8")
        r = self.run_tests("list")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("_helper", r.stdout)

    def test_adapter_check_passes_an_adapter_that_answers_its_contract(self):
        r = self.run_tests("adapter", "check", "fake")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("adapter fake (echo-adapters/fake.py): list 1 test(s), run b1: the contract holds", r.stdout)
        self.assertEqual(self.ran(), ["b1"])  # it runs one listed test; that test's result does not matter

    def test_adapter_check_passes_an_adapter_with_no_test_yet(self):
        self.project_adapter("empty", adapter_source("json.dumps([])"))
        r = self.run_tests("adapter", "check", "empty")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("list 0 test(s): the contract holds", r.stdout)

    def test_adapter_check_names_a_path_that_is_not_repo_relative(self):
        """`--task` and lint match `file` against `git diff --name-only`: a path that only looks right never does."""
        for bad in ("C:/a/b.py", "tests\\sub\\test_x.py", "./tests/test_x.py", "tests//test_x.py"):
            r = self.check_of(adapter_printing(json.dumps([{"id": "d", "file": bad}])))
            self.assertEqual(r.returncode, 1, bad)
            self.assertIn("is not repo-relative with forward slashes", r.stderr)

    def check_of(self, source: str) -> subprocess.CompletedProcess:
        self.project_adapter("bad", source)
        return self.run_tests("adapter", "check", "bad")

    def test_adapter_check_names_a_list_that_is_not_json(self):
        r = self.check_of(adapter_source("'hello'"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("list: stdout is not JSON", r.stderr)

    def test_adapter_check_names_a_test_without_an_id(self):
        r = self.check_of(adapter_source('json.dumps([{"file": "base.fake"}])'))
        self.assertEqual(r.returncode, 1)
        self.assertIn("list: item 0 has no id", r.stderr)

    def test_adapter_check_names_a_test_without_a_file(self):
        r = self.check_of(adapter_source('json.dumps([{"id": "d", "file": "missing.fake"}])'))
        self.assertEqual(r.returncode, 1)
        self.assertIn("list: d: no such file: missing.fake", r.stderr)

    def test_adapter_check_names_a_repeated_id(self):
        r = self.check_of(adapter_source('json.dumps([{"id": "d", "file": "base.fake"},'
                                         '{"id": "d", "file": "base.fake"}])'))
        self.assertEqual(r.returncode, 1)
        self.assertIn("list: id d is listed 2 times", r.stderr)

    def test_adapter_check_names_a_report_that_is_not_json(self):
        r = self.check_of(adapter_source(GOOD_LIST, "'not json'"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("run d: the report is not JSON", r.stderr)

    def test_adapter_check_names_a_report_without_the_test(self):
        r = self.check_of(adapter_source(GOOD_LIST, "json.dumps({})"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("run d: the report has no result for the id it was given", r.stderr)

    def test_adapter_check_names_a_report_without_seconds(self):
        r = self.check_of(adapter_source(GOOD_LIST, 'json.dumps({"d": {"result": "passed"}})'))
        self.assertEqual(r.returncode, 1)
        self.assertIn("run d: no seconds (a number)", r.stderr)

    def test_adapter_check_names_an_adapter_that_is_not_there(self):
        r = self.run_tests("adapter", "check", "nothing")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no adapter nothing in ", r.stderr)

    def owners_file(self, name: str) -> dict:
        return json.loads((self.repo / f"_echo/tests/owners/{name}.json").read_text(encoding="utf-8"))

    def head(self) -> tuple[str, list[str]]:
        """HEAD's subject and the files it changed."""
        out = subprocess.run(["git", "-C", str(self.repo), "show", "--name-only", "--format=%s", "HEAD"],
                             capture_output=True, text=True).stdout.split("\n")
        return out[0], [l for l in out[1:] if l]

    def seed_owners(self) -> None:
        """The catalog as it ships: every test there before it in base.json, committed."""
        r = self.run_tests("owners", "base")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("owners: 1 test(s) into _echo/tests/owners/base.json", r.stdout)
        git(self.repo, "add", "_echo/tests/owners/base.json")
        git(self.repo, "commit", "-q", "-m", "owners base")

    def test_without_base_json_record_refuses_and_writes_nothing(self):
        """Every test would be the first task's: the catalog starts with base.json, on the dev branch."""
        r = self.run_tests("owners", "record", "--task", "7")
        self.assertEqual(r.returncode, 1)
        self.assertIn("owners base` on the dev branch", r.stderr)
        self.assertFalse((self.repo / "_echo/tests/owners").exists())
        self.assertIn("no owner catalog in _echo/tests/owners/ yet", self.run_tests("owners").stderr)

    def test_new_tests_go_to_the_task_s_file_committed_by_echo(self):
        self.seed_owners()
        self.assertEqual(self.owners_file("base"), {"tests": ["fake:b1"]})
        self.commit("more.fake", "t1\nt2\n")
        r = self.run_tests("owners", "record", "--task", "7", "--chain", "chain/x", "--area", "api", "--area", "db")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.owners_file("7"), {"task": 7, "chain": "chain/x", "areas": ["api", "db"],
                                                 "tests": ["fake:t1", "fake:t2"]})
        self.assertEqual(self.head(), ("#7 tests: owner of 2 new test(s)", ["_echo/tests/owners/7.json"]))
        self.assertEqual(git_status(self.repo), "")
        self.assertIn("no new test on this branch", self.run_tests("owners", "record", "--task", "7").stdout)
        self.commit("more.fake", "t1\nt2\nt3\n")  # the work came back and added one
        self.write("half.txt", "not the agent's commit to make\n")
        r = self.run_tests("owners", "record", "--task", "7", "--chain", "chain/x", "--area", "api", "--area", "db")
        self.assertIn("owners: 1 new test(s) of #7 in _echo/tests/owners/7.json, committed: fake:t3", r.stdout)
        self.assertEqual(self.owners_file("7")["tests"], ["fake:t1", "fake:t2", "fake:t3"])
        self.assertEqual(self.head(), ("#7 tests: owner of 1 new test(s)",  # only the newer id
                                       ["_echo/tests/owners/7.json"]))  # only the catalog's file
        self.assertEqual(self.owners_file("base"), {"tests": ["fake:b1"]})

    def test_another_task_writes_its_own_file_and_a_renamed_test_is_new(self):
        self.seed_owners()
        self.commit("more.fake", "t1\n")
        self.run_tests("owners", "record", "--task", "7", "--chain", "chain/x")
        self.commit("more.fake", "t1b\n")  # renamed
        self.commit("other.fake", "o1\n")
        r = self.run_tests("owners", "record", "--task", "8", "--chain", "chain/y")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.owners_file("8")["tests"], ["fake:o1", "fake:t1b"])
        self.assertEqual(self.owners_file("7")["tests"], ["fake:t1"])  # the old id stays where it was

    def test_two_tasks_in_parallel_merge_without_a_conflict(self):
        """Each task writes only its own file: two branches from the same dev both record, both merge cleanly."""
        self.seed_owners()
        for task, branch, name in (("7", "task/7", "x.fake"), ("8", "task/8", "y.fake")):
            git(self.repo, "switch", "-q", "-c", branch, "main")
            self.commit(name, f"{name[0]}1\n{name[0]}2\n")
            r = self.run_tests("owners", "record", "--task", task, "--chain", f"chain/{name[0]}")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        git(self.repo, "switch", "-q", "main")
        for branch in ("task/7", "task/8"):
            r = subprocess.run(["git", "-C", str(self.repo), "merge", "-q", "--no-edit", branch], capture_output=True,
                               text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.owners_file("7")["tests"], self.owners_file("8")["tests"]),
                         (["fake:x1", "fake:x2"], ["fake:y1", "fake:y2"]))
        self.assertEqual(self.owners_file("base"), {"tests": ["fake:b1"]})
        self.assertEqual(self.run_tests("owners").stdout.splitlines()[-1], "5 tests")  # base's one and two of each task

    def test_an_adapter_that_only_lists_ids_and_files_is_enough(self):
        """Nothing is read from test code and nothing runs: `list` with an id and a file per test is all it takes."""
        self.seed_owners()
        self.commit("echo-adapters/bare.py", adapter_source(GOOD_LIST))
        r = self.run_tests("owners", "record", "--task", "9")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.owners_file("9")["tests"], ["bare:d"])
        self.assertEqual(self.ran(), [])

    def test_owners_reads_by_task_chain_and_area(self):
        self.seed_owners()
        self.commit("more.fake", "t1\n")
        self.run_tests("owners", "record", "--task", "7", "--chain", "chain/x", "--area", "api")
        self.commit("other.fake", "o1\n")
        self.run_tests("owners", "record", "--task", "8", "--chain", "chain/y")
        out = self.run_tests("owners").stdout.splitlines()
        self.assertEqual(out, ["fake:b1  base", "fake:o1  #8  chain/y  -", "fake:t1  #7  chain/x  api", "3 tests"])
        ids = lambda *a: [r["id"] for r in json.loads(self.run_tests("owners", "--json", *a).stdout)]  # noqa: E731
        self.assertEqual(ids("--task", "8"), ["fake:o1"])
        self.assertEqual(ids("--chain", "x"), ["fake:t1"])  # the short name too
        self.assertEqual(ids("--chain", "chain/y"), ["fake:o1"])
        self.assertEqual(ids("--area", "api"), ["fake:t1"])
        self.assertEqual(ids("--area", "api", "--task", "8"), [])
        (base,) = [r for r in json.loads(self.run_tests("owners", "--json").stdout) if r["id"] == "fake:b1"]
        self.assertEqual(base, {"id": "fake:b1", "task": None, "chain": None, "areas": []})

    def test_a_torn_catalog_file_is_named(self):
        self.seed_owners()
        self.write("_echo/tests/owners/9.json", "<<<<<<< HEAD\n")
        r = self.run_tests("owners")
        self.assertEqual(r.returncode, 1)
        self.assertIn("_echo/tests/owners/9.json: not JSON", r.stderr)


if __name__ == "__main__":
    unittest.main()
