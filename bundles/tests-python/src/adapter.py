"""Test adapter for Python unittest: the command `tests-python adapter`, contributed to tests:adapters as `python`
(the contract: unit tests, `tests adapter python` checks it).

list FOLDER: reads the sources (tracked and untracked, not ignored), no import. Test files: test_*.py and *_test.py,
in setting `dirs` (default: the whole repo but _echo/). A test is a method test* of a class
in such a file; a class also gets the test methods of its bases defined in the same file. Tags: the string
arguments of a decorator named `tags` (`@tags("exclusive")`, `@helpers.tags("cpu-high", "exclusive")`) on the method and
on its class. Id: the unittest name, module.Class.method; the group (tests sharing setUpClass): module.Class.

run FOLDER IDS REPORT: each group in its own `python` process in FOLDER (several at once: setting `jobs` when set;
else the CPU count shared by this folder and the slots the run is split over — `ECHO_TEST_SLOTS`, at most 16, at
least 1), or each test (setting `isolate`: "test"); the groups start and their tests run in the order of the ids (the report says
"$ordered": true). Seconds per test: from setUp to tearDown; setUpClass is the group's. Load per test: the
machine's CPU and disk load by others than the test over the same span (machine_load of unit tests),
by which the runner scales the speed limit. The report's "$groups" gives each group's wall time (its process:
interpreter start and imports included) and its setup (the time of its setUpClass and tearDownClass). With
isolate "test" no test shares a process, so none has a group (list gives none, the report no "$groups"). The
output of a group with failures is printed.

Hang bound: ECHO_TEST_TIMEOUT (seconds, set by the tests unit from its setting test_timeout; 0 or unset: none). A test
that runs longer is stopped: its group's process writes what it has, that test `timeout`, and exits; the group's
tests after it run in a new process.

Slots: ECHO_TEST_SLOTS (set by the tests unit from the split over borrowed slots; 0 or unset: this folder alone): the
slots shared with this folder, so the automatic `jobs` are the CPU count over slots + 1; setting `jobs` stays the
override.

A group's process runs this file as a script: FOLDER is first on sys.path, never this file's folder, and only the
standard library is imported before the project's tests.
"""
import ast
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path.cwd()  # the folder of the tests: FOLDER of list and run, the child's cwd
TIMEOUT_ENV = "ECHO_TEST_TIMEOUT"  # one test's hard bound in seconds (0 or unset: none)
SLOTS_ENV = "ECHO_TEST_SLOTS"  # borrowed slots the run is split over (0 or unset: solo)
MAX_JOBS = 16
machine_load = None  # the child's: machine_load of unit tests, loaded by its path


def size_jobs(cfg: dict, cores: int | None = None, slots: int | None = None) -> int:
    """Processes at once: setting `jobs` when set (0: automatic), else the CPU count shared by this folder and the
    slots the run borrowed (ECHO_TEST_SLOTS), at least 1, at most 16."""
    explicit = int(cfg.get("jobs") or 0)
    if explicit > 0:
        return explicit
    if cores is None:
        cores = os.cpu_count() or 4
    if slots is None:
        try:
            slots = int(os.environ.get(SLOTS_ENV) or 0)
        except ValueError:
            slots = 0
    return max(1, min(cores // (max(0, slots) + 1), MAX_JOBS))


def load_machine_load(path: str):
    """machine_load by its path, under a name of its own: the project's modules keep theirs."""
    try:
        spec = importlib.util.spec_from_file_location("echo_machine_load", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except (OSError, ImportError):  # without it the runner keeps the bare limits
        return None


def files(dirs: list[str]) -> list[str]:
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.py"], cwd=ROOT,
                         capture_output=True, text=True, encoding="utf-8", check=True).stdout.splitlines()
    keep = []
    for f in sorted(set(out)):
        name = f.rsplit("/", 1)[-1]
        if not (name.startswith("test_") or name.endswith("_test.py")) or not (ROOT / f).exists():
            continue
        if dirs and not any(f == d or f.startswith(d.rstrip("/") + "/") for d in dirs):
            continue
        if not dirs and f.startswith("_echo/"):
            continue
        keep.append(f)
    return keep


def decorator_tags(node) -> set[str]:
    tags = set()
    for d in node.decorator_list:
        if not isinstance(d, ast.Call):
            continue
        f = d.func
        name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
        if name == "tags":
            tags |= {a.value for a in d.args if isinstance(a, ast.Constant) and isinstance(a.value, str)}
    return tags


def parse(source: str, module: str) -> list[tuple[str, str, set[str]]]:
    """(id, group, tags) of the module's tests."""
    classes = {n.name: n for n in ast.parse(source).body if isinstance(n, ast.ClassDef)}

    def methods(cls, seen=()) -> dict[str, set[str]]:
        got = {}
        for b in cls.bases:  # bases first: the class's own methods override theirs
            if isinstance(b, ast.Name) and b.id in classes and b.id not in seen:
                base = classes[b.id]
                got.update({m: t | decorator_tags(base) for m, t in methods(base, (*seen, cls.name)).items()})
        for n in cls.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test"):
                got[n.name] = decorator_tags(n)
            elif isinstance(n, ast.Assign):  # `test_x = None` drops an inherited test
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        got.pop(t.id, None)
        return got

    out = []
    for name, cls in classes.items():
        if not cls.bases:
            continue
        group = f"{module}.{name}"
        for m, tags in methods(cls).items():
            out.append((f"{group}.{m}", group, tags | decorator_tags(cls)))
    return out


def cmd_list(cfg: dict) -> int:
    tests = []
    isolated = cfg["isolate"] == "test"  # a process per test: nothing is shared, no group
    for f in files(cfg["dirs"]):
        module = f[:-3].replace("/", ".")
        try:
            found = parse((ROOT / f).read_text(encoding="utf-8-sig"), module)
        except SyntaxError as e:
            print(f"{f}: {e}", file=sys.stderr)
            return 1
        tests += [{"id": i, "file": f, "tags": sorted(t), **({} if isolated else {"group": g})} for i, g, t in found]
    print(json.dumps(tests))
    return 0


class Timed(unittest.TextTestResult):
    """Records each test's result and seconds."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.report, self.started, self.loads = {}, {}, {}
        self.current = None  # (id, start) of the test running now, for the hang bound

    def startTest(self, test):
        self.loads[test.id()] = machine_load.snapshot() if machine_load else None  # before the clock: not its time
        self.started[test.id()] = time.perf_counter()
        self.current = (test.id(), self.started[test.id()])
        super().startTest(test)

    def stopTest(self, test):
        self.current = None
        super().stopTest(test)

    def done(self, test, result):
        start = self.started.get(test.id())
        seconds = round(time.perf_counter() - start, 3) if start else 0
        if self.report.get(test.id(), {}).get("result") != "failed":
            self.report[test.id()] = {"result": result, "seconds": seconds}
            snap = machine_load.snapshot() if machine_load else None
            # null: could not read it (psutil missing), so the runner says so
            self.report[test.id()]["load"] = machine_load.between(self.loads.get(test.id()), snap) if snap else None

    def addSuccess(self, test):
        super().addSuccess(test)
        self.done(test, "passed")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.done(test, "failed")

    def addError(self, test, err):
        super().addError(test, err)
        if test.id() in self.started:
            self.done(test, "failed")

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.done(test, "skipped")

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self.done(test, "passed")

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self.done(test, "failed")

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            self.done(test, "failed")


def time_fixtures(suite: unittest.TestSuite) -> list[float]:
    """Wraps setUpClass and tearDownClass of the suite's classes; the seconds they take add up in the one item of the
    returned list."""
    spent, classes, active = [0.0], set(), [False]

    def walk(items):
        for t in items:
            walk(t) if isinstance(t, unittest.TestSuite) else classes.add(type(t))
    walk(suite)
    for cls in classes:
        for name in ("setUpClass", "tearDownClass"):
            def timed(inner=getattr(cls, name)):
                if active[0]:  # a base class's fixture called through the subclass's: counted once
                    return inner()
                active[0], began = True, time.perf_counter()
                try:
                    inner()
                finally:
                    active[0] = False
                    spent[0] += time.perf_counter() - began
            setattr(cls, name, staticmethod(timed))
    return spent


def cmd_child(load: str, report: str, ids: list[str]) -> int:
    """In the group's process: the tests by name; a test its group's setup broke fails. The report's "$setup": what the
    classes' fixtures took. LOAD: machine_load's path ("": none)."""
    global machine_load
    machine_load = load_machine_load(load) if load else None
    sys.path[0] = str(ROOT)  # the project's modules, never this file's folder
    suite = unittest.TestLoader().loadTestsFromNames(ids)
    setup = time_fixtures(suite)
    results = []

    def timed(*a, **k):
        results.append(Timed(*a, **k))
        return results[-1]
    bound = float(os.environ.get(TIMEOUT_ENV) or 0)
    if bound > 0:
        threading.Thread(target=watch, args=(results, bound, report, setup), daemon=True).start()
    runner = unittest.TextTestRunner(stream=sys.stdout, verbosity=1, resultclass=timed)
    result = runner.run(suite)
    out = result.report
    if result.errors or result.failures:
        for i in ids:
            out.setdefault(i, {"result": "failed", "seconds": 0})
    Path(report).write_text(json.dumps({**out, "$setup": round(setup[0], 3)}), encoding="utf-8")
    return 0


def watch(results: list, bound: float, report: str, setup: list[float]) -> None:
    """The hang bound in the group's process: a test running over `bound` seconds is reported `timeout` with what ran
    before it, and the process ends at once (a hung test cannot be stopped otherwise)."""
    while True:
        time.sleep(min(1.0, bound / 4))
        if not results or results[-1].current is None:
            continue
        test_id, start = results[-1].current
        took = time.perf_counter() - start
        if took > bound:
            out = {**results[-1].report, test_id: {"result": "timeout", "seconds": round(took, 3)},
                   "$setup": round(setup[0], 3)}
            Path(report).write_text(json.dumps(out), encoding="utf-8")
            print(f"timeout: {test_id} ran over {bound:g}s and was stopped", flush=True)
            os._exit(3)


def child(ids: list[str], load: str, report: Path) -> tuple[subprocess.CompletedProcess, dict]:
    r = subprocess.run([sys.executable, str(Path(__file__).resolve()), "child", load, str(report), *ids], cwd=ROOT,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        got = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}
    except ValueError:
        got = {}
    report.unlink(missing_ok=True)
    return r, got


def run_part(ids: list[str], load: str, whole_group: bool = True) -> tuple[dict, str, dict]:
    """(the tests' results, the output when something failed, the group's times: {group: {"seconds", "setup"}}).
    A test stopped by the hang bound: the tests after it run in a new process."""
    got, outs, setup, left = {}, [], None, list(ids)
    began = time.perf_counter()
    with tempfile.TemporaryDirectory() as d:
        while left:
            r, part = child(left, load, Path(d) / "part.json")
            setup = part.pop("$setup", setup)
            got.update(part)
            outs.append(r.stdout + r.stderr)
            if not any(v.get("result") == "timeout" for v in part.values()):
                break
            left = [i for i in left if i not in got]
    wall = round(time.perf_counter() - began, 3)
    groups = {ids[0].rsplit(".", 1)[0]: {"seconds": wall, "setup": setup}} if whole_group and ids else {}
    bad = r.returncode != 0 or any(v.get("result") in ("failed", "timeout") for v in got.values()) \
        or len(got) < len(ids)
    return got, "".join(outs) if bad else "", groups


def cmd_run(cfg: dict, ids_file: str, report: str, load: str) -> int:
    ids = [l.strip() for l in Path(ids_file).read_text(encoding="utf-8").splitlines() if l.strip()]
    parts: dict[str, list[str]] = {}
    for i in ids:
        parts.setdefault(i if cfg["isolate"] == "test" else i.rsplit(".", 1)[0], []).append(i)
    jobs = size_jobs(cfg)
    results, groups = {}, {}
    with ThreadPoolExecutor(max(1, jobs)) as pool:
        for got, out, times in pool.map(lambda p: run_part(p, load, cfg["isolate"] != "test"), parts.values()):
            results.update(got)
            groups.update(times)
            if out:
                print(out, flush=True)
    done = {i: results[i] for i in ids if i in results}
    Path(report).write_text(json.dumps({**done, "$ordered": True, **({"$groups": groups} if groups else {})}), encoding="utf-8")
    return 0


USAGE = "usage: tests-python adapter list FOLDER | run FOLDER IDS REPORT"


def adapter(api, argv: list[str]) -> int:
    """The command `adapter`: list or run in FOLDER with the unit's settings."""
    global ROOT
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    if not ((argv[:1] == ["list"] and len(argv) == 2) or (argv[:1] == ["run"] and len(argv) == 4)):
        print(USAGE, file=sys.stderr)
        return 2
    ROOT = Path(argv[1]).resolve()
    if argv[0] == "list":
        return cmd_list(api.settings)
    from echo_ext.tests import machine_load as ml
    return cmd_run(api.settings, argv[2], argv[3], ml.__file__ or "")


if __name__ == "__main__":  # a group's process: `adapter.py child LOAD REPORT ID...`, cwd FOLDER
    if sys.argv[1:2] != ["child"] or len(sys.argv) < 4:
        sys.exit(USAGE)
    sys.exit(cmd_child(sys.argv[2], sys.argv[3], sys.argv[4:]))
