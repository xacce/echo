"""Tests: tags, runs, and proof that the code at HEAD passed them. Run through `python _echo/echo.py run tests ...`.

  list  [SELECT]            tests, their tags, state on HEAD and number of runs
  run   [SELECT] [--force]  run the selected tests not yet passed on HEAD; exclusive ones alone, one by one, last
  check [SELECT]            every selected test is classified and passed on HEAD
  lint  [--staged]          every test is classified (only tests in staged files with --staged)

SELECT: --tag T (the test has every one), --not T (has none of them), --task (tests in files the current branch
changed since it left main: the task's tests). ECHO_TESTS_NOT=T,T adds `--not` for each (a pipeline that never runs
some speed, e.g. very-slow, sets it for the PR check).

Tags are the test framework's categories. Speed, exactly one: fast, slow, very-slow. Load, at most one level per
resource: cpu-, gpu-, disk- low|mid|high; none means low. perf: the test proves performance. exclusive: the test
runs alone. Other categories are allowed and ignored.

A test passed on HEAD when its latest run on a commit that differs from HEAD only in ignored files passed (or was
skipped by the framework). Ignored files: `_echo/tests-ignore.txt`, one glob per line (`*` also matches `/`);
without the file: *.md and _echo/*. Runs on a working tree with other uncommitted changes are not recorded.
Runs are kept in <git-common-dir>/echo-tests/runs.jsonl: local to the clone, shared by its worktrees.

Adapters run the tests of one language or runner: `_echo/scripts/test-adapters/NAME.py`, from the repo root:
  NAME.py list              stdout: JSON [{"id": ID, "file": REPO_PATH, "tags": [TAG, ...]}, ...]
  NAME.py run IDS REPORT    IDS: a file, one ID per line. Writes REPORT: JSON {ID: {"result": "passed" | "failed"
                            | "skipped", "seconds": N}}. A test missing from the report did not run (an error).
Test ids are NAME:ID.
"""
import argparse
import fnmatch
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
ECHO = HERE.parent
ROOT = ECHO.parent
ADAPTERS = HERE / "test-adapters"

SPEED = ("fast", "slow", "very-slow")
LOADS = ("cpu", "gpu", "disk")
LEVELS = ("low", "mid", "high")
DEFAULT_IGNORE = ("*.md", "_echo/*")
OK = ("passed", "skipped")


class TestsError(Exception):
    pass


def git(*args: str, check: bool = True) -> str:
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if check and r.returncode != 0:
        raise TestsError(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def lines_of(out: str) -> list[str]:
    return [l for l in out.splitlines() if l]


@dataclass
class Test:
    id: str
    adapter: str
    file: str
    tags: frozenset[str]

    @property
    def local_id(self) -> str:
        return self.id.split(":", 1)[1]

    def problems(self) -> list[str]:
        out = []
        speed = [t for t in SPEED if t in self.tags]
        if len(speed) != 1:
            out.append(f"needs exactly one speed tag ({', '.join(SPEED)}), has {', '.join(speed) or 'none'}")
        for load in LOADS:
            levels = [f"{load}-{l}" for l in LEVELS if f"{load}-{l}" in self.tags]
            if len(levels) > 1:
                out.append(f"several {load} levels: {', '.join(levels)}")
        return out

    def effective_tags(self) -> frozenset[str]:
        missing = {f"{load}-low" for load in LOADS if not any(f"{load}-{l}" in self.tags for l in LEVELS)}
        return self.tags | missing


def adapters() -> list[Path]:
    return sorted(ADAPTERS.glob("*.py")) if ADAPTERS.exists() else []


def discover() -> list[Test]:
    tests = []
    for a in adapters():
        r = subprocess.run([sys.executable, str(a), "list"], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8")
        if r.returncode != 0:
            raise TestsError(f"adapter {a.stem}: list failed: {(r.stderr or r.stdout).strip()}")
        try:
            items = json.loads(r.stdout)
            tests += [Test(f"{a.stem}:{t['id']}", a.stem, t["file"], frozenset(t.get("tags", []))) for t in items]
        except (ValueError, KeyError, TypeError) as e:
            raise TestsError(f"adapter {a.stem}: bad list output: {e}")
    return tests


def ignore_globs() -> list[str]:
    p = ECHO / "tests-ignore.txt"
    if not p.exists():
        return list(DEFAULT_IGNORE)
    return [l.strip() for l in p.read_text(encoding="utf-8-sig").splitlines() if l.strip() and not l.startswith("#")]


def ignored(path: str, globs: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, g) for g in globs)


def dirty(globs: list[str]) -> list[str]:
    files = lines_of(git("diff", "--name-only", "HEAD")) + lines_of(git("ls-files", "--others", "--exclude-standard"))
    return [f for f in files if not ignored(f, globs)]


def task_files() -> set[str]:
    import pr
    b = os.environ.get("ECHO_PR_BASE") or pr.base(ROOT, fetch=False)
    mb = git("merge-base", b, "HEAD", check=False)
    return set(lines_of(git("diff", "--name-only", mb, "HEAD"))) if mb else set()


class Runs:
    """The run journal and what it proves about HEAD."""

    def __init__(self, globs: list[str]):
        common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir"))
        self.path = common / "echo-tests" / "runs.jsonl"
        self.globs = globs
        self.head = git("rev-parse", "HEAD")
        self.by_test: dict[str, list[dict]] = {}
        self._same: dict[str, bool] = {self.head: True}
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rec = json.loads(line)
                    self.by_test.setdefault(rec["test"], []).append(rec)

    def same_code(self, commit: str) -> bool:
        if commit not in self._same:
            r = subprocess.run(["git", "diff", "--name-only", commit, self.head], cwd=ROOT, capture_output=True,
                               text=True, encoding="utf-8")
            self._same[commit] = r.returncode == 0 and all(ignored(f, self.globs) for f in lines_of(r.stdout))
        return self._same[commit]

    def state(self, test_id: str) -> str:
        """passed / skipped / failed / missing on HEAD; stale: runs only on other code; never: no runs."""
        runs = self.by_test.get(test_id, [])
        for rec in reversed(runs):
            if self.same_code(rec["commit"]):
                return rec["result"]
        return "stale" if runs else "never"

    def proven(self, test_id: str) -> bool:
        return self.state(test_id) in OK

    def append(self, results: dict[str, dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        at = time.strftime("%Y-%m-%dT%H:%M:%S")
        with self.path.open("a", encoding="utf-8") as f:
            for tid, r in results.items():
                f.write(json.dumps({"test": tid, "commit": self.head, "result": r["result"],
                                    "seconds": r.get("seconds"), "at": at}) + "\n")


def select(tests: list[Test], tags: list[str], nots: list[str], task: bool) -> list[Test]:
    files = task_files() if task else None
    out = []
    for t in tests:
        eff = t.effective_tags()
        if all(x in eff for x in tags) and not any(x in eff for x in nots) and (files is None or t.file in files):
            out.append(t)
    return out


def unclassified(tests: list[Test]) -> list[str]:
    return [f"{t.id} ({t.file}): {'; '.join(t.problems())}" for t in tests if t.problems()]


def call_adapter(adapter: str, tests: list[Test]) -> dict[str, dict]:
    with tempfile.TemporaryDirectory() as d:
        ids, report = Path(d) / "ids.txt", Path(d) / "report.json"
        ids.write_text("".join(t.local_id + "\n" for t in tests), encoding="utf-8")
        subprocess.run([sys.executable, str(ADAPTERS / f"{adapter}.py"), "run", str(ids), str(report)], cwd=ROOT)
        try:
            got = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}
        except ValueError:
            got = {}
    out = {}
    for t in tests:
        r = got.get(t.local_id)
        out[t.id] = r if isinstance(r, dict) and r.get("result") in ("passed", "failed", "skipped") \
            else {"result": "missing"}
    return out


def batches(tests: list[Test]) -> list[tuple[str, list[Test]]]:
    """Per adapter: the shared tests in one call; then every exclusive test alone."""
    shared, alone = {}, []
    for t in tests:
        if "exclusive" in t.tags:
            alone.append((t.adapter, [t]))
        else:
            shared.setdefault(t.adapter, []).append(t)
    return list(shared.items()) + alone


def cmd_list(tests: list[Test], runs: Runs) -> int:
    for t in tests:
        n = len(runs.by_test.get(t.id, []))
        problems = t.problems()
        mark = f"  UNCLASSIFIED: {'; '.join(problems)}" if problems else ""
        print(f"{t.id}  [{' '.join(sorted(t.tags))}]  {runs.state(t.id)}, {n} run{'s' * (n != 1)}{mark}")
    print(f"{len(tests)} test{'s' * (len(tests) != 1)}")
    return 0


def cmd_run(tests: list[Test], runs: Runs, force: bool) -> int:
    bad = unclassified(tests)
    if bad:
        raise TestsError("tests without classification; tag them first:\n  " + "\n  ".join(bad))
    todo = [t for t in tests if force or not runs.proven(t.id)]
    if len(todo) < len(tests):
        print(f"{len(tests) - len(todo)} test(s) already passed on this code; not run again (--force runs them)")
    if not todo:
        return 0
    results = {}
    for adapter, group in batches(todo):
        results.update(call_adapter(adapter, group))
    bad = {tid: r["result"] for tid, r in results.items() if r["result"] not in OK}
    for tid, res in bad.items():
        print(f"{res}: {tid}")
    print(f"{len(results) - len(bad)} passed or skipped, {len(bad)} failed or not run")
    changed = dirty(runs.globs)
    if changed:
        print(f"not recorded: uncommitted changes ({', '.join(changed[:5])}{', ...' if len(changed) > 5 else ''}); "
              "commit and run again to prove these tests")
    else:
        runs.append(results)
    return 1 if bad else 0


def cmd_check(tests: list[Test], runs: Runs, argv: list[str]) -> int:
    errors = unclassified(tests)
    if errors:
        errors = ["tests without classification; tag them:"] + [f"  {e}" for e in errors]
    pending = [f"  {t.id}: {runs.state(t.id)}" for t in tests if not runs.proven(t.id)]
    if pending:
        cmd = shlex.join(["python", "_echo/echo.py", "run", "tests", "run", *argv])
        errors += ["tests not passed on this commit:"] + pending + [
            f"run `{cmd}`; for each failure find out whether the code or the test is wrong and fix that cause "
            "(never loosen or skip a test to make it pass), commit"]
    if errors:
        print("\n".join(errors))
        return 1
    return 0


def cmd_lint(tests: list[Test], staged: bool) -> int:
    if staged:
        files = set(lines_of(git("diff", "--cached", "--name-only")))
        tests = [t for t in tests if t.file in files]
    errors = unclassified(tests)
    if errors:
        print("tests without classification (speed: fast|slow|very-slow; load: cpu|gpu|disk-low|mid|high):\n  "
              + "\n  ".join(errors))
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    p = argparse.ArgumentParser(prog="tests", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("list", "run", "check"):
        s = sub.add_parser(name)
        s.add_argument("--tag", action="append", default=[])
        s.add_argument("--not", dest="nots", action="append", default=[])
        s.add_argument("--task", action="store_true")
        if name == "run":
            s.add_argument("--force", action="store_true")
    s = sub.add_parser("lint"); s.add_argument("--staged", action="store_true")
    args = p.parse_args(argv)
    try:
        tests = discover()
        if args.cmd == "lint":
            return cmd_lint(tests, args.staged)
        if not adapters():
            print(f"no test adapters in {ADAPTERS.relative_to(ROOT).as_posix()}/; install one (e.g. bundle "
                  "tests-dotnet) or write your own")
        nots = args.nots + [t for t in os.environ.get("ECHO_TESTS_NOT", "").split(",") if t.strip()]
        tests = select(tests, args.tag, nots, args.task)
        runs = Runs(ignore_globs())
        if args.cmd == "list":
            return cmd_list(tests, runs)
        if args.cmd == "run":
            return cmd_run(tests, runs, args.force)
        return cmd_check(tests, runs, argv[1:])
    except TestsError as e:
        print(f"tests: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
