"""`echo test`: build the tree, run its units' tests (spec/build.md, Tests). One runner, two faces:

  test [unit ...]            the named units and every unit that requires them (all units when core is named or none
                             is): a line per unit, the output of what failed; exit 1 when something failed
  test --list [unit ...]     the tests:adapters `list`: JSON [{id, file, tags, group, incomplete?}]; an item
                             `incomplete` (a module that failed to import or a module-level SkipTest) says the
                             listing is partial and still runs as the failing test; an ordinary skipped method does
                             not
  test --run IDS REPORT      the tests:adapters `run`: the ids (a file, one a line); REPORT {id: {result, seconds},
                             "$ordered": true, "$groups": {group: {seconds, setup}}}

A test's id: `<unit>/alone` (the unit's `check` with only what it requires, testkit.alone) and
`<unit>/<module.Class.method>` (unittest discovery over the unit's tests/); its group `<unit>/<module.Class>`. Each
group runs in its own process in the unit's tests/, several at once (the cores shared by the slots a run is split over
— `ECHO_TEST_SLOTS`, at least 1, at most 16), with the testkit environment: ECHO_TEST_SET
(the tree's set), ECHO_TEST_BUILDS, the built core on PYTHONPATH, no other ECHO_* variable.

`python -m echo.testing list` and `python -m echo.testing child REPORT ID...` are the processes' own entries."""
from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import build, sets, testkit, trees
from .errors import EchoError

ALONE = "alone"
USAGE = "usage: test [unit ...] | test --list [unit ...] | test --run IDS REPORT  (each may take --tree DIR)"
SLOTS_ENV = "ECHO_TEST_SLOTS"  # borrowed slots a split run uses: cores are shared by slots + 1 parts
MAX_JOBS = 16


def jobs(cores: int | None = None, slots: int | None = None) -> int:
    """Processes of one run: the cores shared by the borrowed slots and this folder (slots + 1 parts), at least 1,
    at most 16; slots defaults to ECHO_TEST_SLOTS (0 or unset: solo, as before)."""
    if cores is None:
        cores = os.cpu_count() or 4
    if slots is None:
        try:
            slots = int(os.environ.get(SLOTS_ENV) or 0)
        except ValueError:
            slots = 0
    return max(1, min(cores // (max(0, slots) + 1), MAX_JOBS))


def tree_set(tree: Path, out: Path) -> tuple[Path, dict]:
    """Every unit of `tree` built into `out`; the set of them all."""
    found = trees.discover(tree)
    if "core" not in found:
        raise EchoError(f"{tree}: no core/ to test against")
    trees.build_units(found, found, out, f"tree:{tree}")
    members = [found[n] for n in sets.closure(found, list(found))]
    sets.check(members)
    return sets.write(sets.document(members), out), found


def dependents(found: dict, names: list[str]) -> list[str]:
    if not names or "core" in names:
        return sorted(found)
    out = set(names)
    grew = True
    while grew:
        grew = False
        for n, u in found.items():
            if n not in out and set(u.requires) & out:
                out.add(n)
                grew = True
    return sorted(out)


class Tree:
    """The built tree: its units, the set, the tests' environment."""

    def __init__(self, tree: Path, common_dir: Path):
        self.tree = tree = tree.resolve()  # list_unit names files, resolved, relative to it
        self.out = common_dir / "echo" / "build"
        self.set_path, self.found = tree_set(tree, self.out)
        core = self.found["core"]
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith("ECHO_")},
                    "ECHO_TEST_SET": str(self.set_path), "ECHO_TEST_BUILDS": str(self.out),
                    "PYTHONPATH": str(build.artifact_dir(self.out, core, core.hash) / "py"),
                    "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}

    def tests_dir(self, unit: str) -> Path:
        return self.found[unit].path / "tests"

    def unknown(self, names) -> None:
        bad = sorted(set(names) - set(self.found))
        if bad:
            raise EchoError(f"no unit {', '.join(bad)} in {self.tree}")

    def child(self, cwd: Path, *argv: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "echo.testing", *argv], cwd=cwd, env=self.env,
                              capture_output=True, text=True, encoding="utf-8", errors="replace")

    def list_unit(self, unit: str) -> list[dict]:
        """The unit's tests: its alone check, then what discovery finds in its tests/."""
        rel = lambda p: Path(p).resolve().relative_to(self.tree).as_posix()
        out = [{"id": f"{unit}/{ALONE}", "file": rel(self.found[unit].path / "unit.json"), "tags": []}]
        tests = self.tests_dir(unit)
        if not tests.is_dir():
            return out
        r = self.child(tests, "list")
        if r.returncode != 0:
            raise EchoError(f"{unit}: its tests could not be listed:\n{r.stdout}{r.stderr}")
        for t in json.loads(r.stdout):
            file = Path(t["file"]) if t["file"] else tests
            try:
                file = rel(file)
            except ValueError:
                file = rel(tests)
            row = {"id": f"{unit}/{t['id']}", "file": file, "tags": [], "group": f"{unit}/{t['group']}"}
            if t.get("incomplete"):
                row["incomplete"] = t["incomplete"]  # e.g. a module that failed to import: discovery is partial
            out.append(row)
        return out

    def list(self, names: list[str]) -> list[dict]:
        self.unknown(names)
        units = dependents(self.found, names)
        with ThreadPoolExecutor(max(1, min(len(units), os.cpu_count() or 4))) as pool:
            return [t for got in pool.map(self.list_unit, units) for t in got]

    def run_part(self, unit: str, ids: list[str]) -> tuple[dict, str, dict]:
        """One group (or one alone check): (results by full id, the output when something failed, its group's times)."""
        began = time.perf_counter()
        if ids == [ALONE]:
            r = subprocess.run([sys.executable, "-c",
                                f"import sys; from echo import testkit; sys.exit(testkit.alone({unit!r}))"],
                               cwd=self.out, env=self.env, capture_output=True, text=True, encoding="utf-8",
                               errors="replace")
            ok = r.returncode == 0
            got = {f"{unit}/{ALONE}": {"result": "passed" if ok else "failed",
                                       "seconds": round(time.perf_counter() - began, 3)}}
            return got, "" if ok else f"{unit}/{ALONE}:\n{r.stdout}{r.stderr}", {}
        with tempfile.TemporaryDirectory() as d:
            report = Path(d) / "part.json"
            r = self.child(self.tests_dir(unit), "child", str(report), *ids)
            try:
                got = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}
            except ValueError:
                got = {}
        setup = got.pop("$setup", None)
        got = {f"{unit}/{i}": v for i, v in got.items()}
        full = [f"{unit}/{i}" for i in ids]
        bad = r.returncode != 0 or len(got) < len(ids) or any(v.get("result") == "failed" for v in got.values())
        group = f"{unit}/{ids[0].rsplit('.', 1)[0]}"
        times = {group: {"seconds": round(time.perf_counter() - began, 3), "setup": setup}}
        for i in full:
            got.setdefault(i, {"result": "failed", "seconds": 0})
        return got, f"{group}:\n{r.stdout}{r.stderr}" if bad else "", times

    def run(self, ids: list[str]) -> tuple[dict, dict, list[str]]:
        """The ids, a group a process: (results in the ids' order, the groups' times, the failed parts' output)."""
        testkit.sweep_temp_dirs()
        parts: dict[tuple, list[str]] = {}
        for i in ids:
            unit, _, test = i.partition("/")
            if unit not in self.found or not test:
                raise EchoError(f"no test {i}: an id is <unit>/{ALONE} or <unit>/<module.Class.method>")
            key = (unit, ALONE) if test == ALONE else (unit, test.rsplit(".", 1)[0])
            parts.setdefault(key, []).append(test)
        results, groups, outputs = {}, {}, []
        with ThreadPoolExecutor(min(len(parts) or 1, jobs())) as pool:
            for got, out, times in pool.map(lambda kv: self.run_part(kv[0][0], kv[1]), parts.items()):
                results.update(got)
                groups.update(times)
                if out:
                    outputs.append(out)
        return {i: results[i] for i in ids if i in results}, groups, outputs


def run(rt, argv: list[str]) -> int:
    return run_tree(rt.root, rt.common_dir, argv)


def run_tree(root: Path, common_dir: Path, argv: list[str]) -> int:
    args = list(argv)
    tree = root
    if "--tree" in args:
        i = args.index("--tree")
        if i + 1 >= len(args):
            raise EchoError(USAGE)
        tree = Path(args[i + 1]).resolve()
        del args[i:i + 2]
    t = Tree(tree, common_dir)
    if args[:1] == ["--list"]:
        print(json.dumps(t.list(args[1:])))
        return 0
    if args[:1] == ["--run"]:
        if len(args) != 3:
            raise EchoError(USAGE)
        ids = [x.strip() for x in Path(args[1]).read_text(encoding="utf-8").splitlines() if x.strip()]
        results, groups, outputs = t.run(ids)
        for out in outputs:
            print(out, flush=True)
        Path(args[2]).write_text(json.dumps({**results, "$ordered": True, "$groups": groups}), encoding="utf-8")
        return 0
    if any(a.startswith("-") for a in args):
        raise EchoError(USAGE)
    listed = t.list(args)
    results, _, outputs = t.run([x["id"] for x in listed])
    for out in outputs:
        print(out[-6000:], flush=True)
    by_unit: dict[str, list] = {}
    for i, r in results.items():
        by_unit.setdefault(i.partition("/")[0], []).append((i, r["result"]))
    failed = []
    for unit in sorted(by_unit):
        bad = [i for i, res in by_unit[unit] if res == "failed"]
        print(f"{unit}: {len(by_unit[unit])} test(s), {'FAILED ' + str(len(bad)) if bad else 'OK'}")
        failed += bad
    if failed:
        print("failed:\n" + "\n".join(f"  {i}" for i in failed))
        return 1
    print(f"test: {len(by_unit)} unit(s) ok")
    return 0


# --- the processes' side: run in a unit's tests/ with the testkit environment --------------------------------------

def _cases(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from _cases(t)
        else:
            yield t


def child_list() -> int:
    """Discovery in the current directory (a unit's tests/): JSON [{id, file, group, incomplete?}]; a module that
    does not import is one test, named by the module, that fails when run and marks the listing incomplete; a module
    skip at import is incomplete too, while an ordinary skipped method stays complete."""
    sys.path.insert(0, os.getcwd())
    found = []
    for t in _cases(unittest.TestLoader().discover(".", top_level_dir=".")):
        kind = type(t).__name__
        if kind == "_FailedTest":
            name = t.id().rsplit(".", 1)[-1]
            found.append({"id": name, "file": str(Path(name.replace(".", "/") + ".py").resolve()), "group": name,
                          "incomplete": "module did not import"})
            continue
        try:
            file = inspect.getsourcefile(type(t)) or ""
        except TypeError:
            file = ""
        row = {"id": t.id(), "file": file, "group": t.id().rsplit(".", 1)[0]}
        if kind == "ModuleSkipped":
            row["incomplete"] = "module skipped at import"
        found.append(row)
    print(json.dumps(found))
    return 0


class Timed(unittest.TextTestResult):
    """Each test's result and seconds (setUp to tearDown)."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.report, self.started = {}, {}

    def startTest(self, test):
        self.started[test.id()] = time.perf_counter()
        super().startTest(test)

    def done(self, test, result):
        start = self.started.get(test.id())
        if self.report.get(test.id(), {}).get("result") != "failed":
            self.report[test.id()] = {"result": result,
                                      "seconds": round(time.perf_counter() - start, 3) if start else 0}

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


def child_run(report: str, ids: list[str]) -> int:
    """One group's tests by name; when anything broke, every id without a result failed. "$setup": what the
    classes' setUpClass and tearDownClass took."""
    sys.path.insert(0, os.getcwd())
    suite = unittest.TestLoader().loadTestsFromNames(ids)
    spent, active = [0.0], [False]
    for cls in {type(t) for t in _cases(suite)}:
        for name in ("setUpClass", "tearDownClass"):
            def timed(inner=getattr(cls, name)):
                if active[0]:
                    return inner()
                active[0], began = True, time.perf_counter()
                try:
                    inner()
                finally:
                    active[0] = False
                    spent[0] += time.perf_counter() - began
            setattr(cls, name, staticmethod(timed))
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=1, resultclass=Timed).run(suite)
    out = result.report
    if result.errors or result.failures:
        for i in ids:
            out.setdefault(i, {"result": "failed", "seconds": 0})
    Path(report).write_text(json.dumps({**out, "$setup": round(spent[0], 3)}), encoding="utf-8")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["list"]:
        sys.exit(child_list())
    if sys.argv[1:2] == ["child"] and len(sys.argv) >= 4:
        sys.exit(child_run(sys.argv[2], sys.argv[3:]))
    sys.exit("usage: python -m echo.testing list | child REPORT ID...")
