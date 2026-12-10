"""Test adapter for Python unittest. See scripts/tests.py for the contract.

list: reads the sources (tracked and untracked, not ignored), no import. Test files: test_*.py and *_test.py,
in "dirs" of _echo/tests-python.json (default: the whole repo but _echo/). A test is a method test* of a class
in such a file; a class also gets the test methods of its bases defined in the same file. Tags: the string
arguments of a decorator named `tags` (`@tags("exclusive")`, `@helpers.tags("cpu-high", "exclusive")`) on the method and
on its class. Id: the unittest name, module.Class.method; the group (tests sharing setUpClass): module.Class.

run: each group in its own `python` process (several at once: "jobs", default the CPU count up to 16), or each
test ("isolate": "test"). The ids' order is kept: a group's tests run in their order in its process, the groups
start in the order of their first id (several at once, so they overlap). Seconds per test: from setUp to tearDown;
setUpClass is the group's. Load per test: the machine's CPU and disk load by others than the test over the same
span (scripts/machine_load.py of bundle tests),
by which the runner scales the speed limit. The report adds "_groups": {GROUP: SECONDS}, each group process's wall
time (under "isolate" the key is a test's id: no group process to time). The output of a group with failures is
printed.
"""
import ast
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "_echo" / "tests-python.json"


def load_machine_load():
    """scripts/machine_load.py by its path: scripts/ on sys.path would shadow the project's modules in its tests."""
    path = Path(__file__).resolve().parents[1] / "machine_load.py"
    try:
        spec = importlib.util.spec_from_file_location("echo_machine_load", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except (OSError, ImportError):  # without it the runner keeps the bare limits
        return None


machine_load = load_machine_load()


def config() -> dict:
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8-sig")) if CONFIG.exists() else {}
    except ValueError:
        return {}


def files(dirs: list[str]) -> list[str]:
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.py"], cwd=ROOT,
                         capture_output=True, text=True, encoding="utf-8").stdout.splitlines()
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


def cmd_list() -> int:
    tests = []
    for f in files(config().get("dirs") or []):
        module = f[:-3].replace("/", ".")
        try:
            found = parse((ROOT / f).read_text(encoding="utf-8-sig"), module)
        except SyntaxError as e:
            print(f"{f}: {e}", file=sys.stderr)
            return 1
        tests += [{"id": i, "file": f, "group": g, "tags": sorted(t)} for i, g, t in found]
    print(json.dumps(tests))
    return 0


class Timed(unittest.TextTestResult):
    """Records each test's result and seconds."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.report, self.started, self.loads = {}, {}, {}

    def startTest(self, test):
        self.loads[test.id()] = machine_load.snapshot() if machine_load else None  # before the clock: not its time
        self.started[test.id()] = time.perf_counter()
        super().startTest(test)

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


def cmd_child(report: str, ids: list[str]) -> int:
    """In the group's process: the tests by name; a test its group's setup broke fails."""
    sys.path.insert(0, str(ROOT))
    suite = unittest.TestLoader().loadTestsFromNames(ids)
    runner = unittest.TextTestRunner(stream=sys.stdout, verbosity=1, resultclass=Timed)
    result = runner.run(suite)
    out = result.report
    if result.errors or result.failures:
        for i in ids:
            out.setdefault(i, {"result": "failed", "seconds": 0})
    Path(report).write_text(json.dumps(out), encoding="utf-8")
    return 0


def run_part(ids: list[str]) -> tuple[dict, str]:
    with tempfile.TemporaryDirectory() as d:
        report = Path(d) / "part.json"
        r = subprocess.run([sys.executable, str(Path(__file__).resolve()), "child", str(report), *ids], cwd=ROOT,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        try:
            got = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}
        except ValueError:
            got = {}
    bad = r.returncode != 0 or any(v.get("result") == "failed" for v in got.values()) or len(got) < len(ids)
    return got, (r.stdout + r.stderr) if bad else ""


def run_part_timed(item: tuple[str, list[str]]) -> tuple[str, float, dict, str]:
    """One part's process: its wall time is the group's cost against the sum of its tests' times. The key is the
    part's own: a class, or under "isolate" a test's id (no class process to time: the runner prints no cost)."""
    key, ids = item
    began = time.perf_counter()
    got, out = run_part(ids)
    return key, round(time.perf_counter() - began, 3), got, out


def cmd_run(ids_file: str, report: str) -> int:
    ids = [l.strip() for l in Path(ids_file).read_text(encoding="utf-8").splitlines() if l.strip()]
    cfg = config()
    parts: dict[str, list[str]] = {}
    for i in ids:
        parts.setdefault(i if cfg.get("isolate") == "test" else i.rsplit(".", 1)[0], []).append(i)
    jobs = int(cfg.get("jobs") or min(os.cpu_count() or 4, 16))
    results, groups = {}, {}
    with ThreadPoolExecutor(max(1, jobs)) as pool:
        for group, seconds, got, out in pool.map(run_part_timed, parts.items()):
            results.update(got)
            groups[group] = round(groups.get(group, 0.0) + seconds, 3)
            if out:
                print(out, flush=True)
    out = {i: results[i] for i in ids if i in results}
    out["_groups"] = groups
    Path(report).write_text(json.dumps(out), encoding="utf-8")
    return 0


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    if argv[:1] == ["list"]:
        return cmd_list()
    if argv[:1] == ["run"] and len(argv) == 3:
        return cmd_run(argv[1], argv[2])
    if argv[:1] == ["child"] and len(argv) >= 2:
        return cmd_child(argv[1], argv[2:])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
