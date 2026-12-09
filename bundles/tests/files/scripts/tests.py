"""Tests: tags, runs, and proof that the code at HEAD passed them. Run through `python _echo/echo.py run tests ...`.

  list  [SELECT]            tests, their tags, state on HEAD and number of runs
  run   [SELECT] [--force] [--budget SECONDS]
                            run the selected tests not yet passed on HEAD; exclusive ones alone, one by one, last.
                            --budget: the whole run's wall clock; over it the run is killed (exit code 3)
  check [SELECT]            every selected test is classified and passed on HEAD
  lint  [--staged]          every test is classified (only tests in staged files with --staged)
  deps                      install psutil for the load below (pip, user site), run on echo:bundles-changed;
                            when pip fails, a record in `problems` and limits work unscaled

SELECT: --tag T (the test has every one), --not T (has none of them), --task (tests in files the current branch
changed since it left main: the task's tests), --id ID (only these tests, NAME:ID as `list` prints them). ECHO_TESTS_NOT=T,T adds `--not` for each (a pipeline that never runs
some speed, e.g. very-slow, sets it for the PR check).

Tags are the test framework's categories. Speed, exactly one: fast, medium, slow, very-slow. Each speed is a
limit on one test's time: fast 1.5s, medium 5s, slow 15s, very-slow 150s ("tests": {"limits": {...}} in
_echo/config.json changes them); a test over its limit fails (too-slow) even when it passed. The limit grows with
the machine's load by others while the test ran, when its adapter reports that load (scripts/machine_load.py: CPU
and disk busy share u, from psutil counters read when the test starts and ends, its own CPU time left out):
too-slow only over limit x min(cap, 1 / (1 - u)), cap 5 ("tests": {"load_cap": N}, 1: off); CPU counts only
once the others and the test use 90% of the cores (a run keeping every core busy gets the cap). The output names a
test that passed only thanks to that, and the tests whose limits were not scaled (psutil missing, or an adapter
that reports no load, e.g. dotnet). On a quiet machine the multiplier is 1, so a test really over its limit fails
there; a test that is too slow but always runs under load is not caught (runs.jsonl keeps the data). Load tags, at most one level per
resource: cpu-, gpu-, disk- low|mid|high; none means low. perf: the test proves performance. exclusive: the test
runs alone. Other categories are allowed and ignored.

A test passed on HEAD when its latest run on a commit that differs from HEAD only in ignored files passed (or was
skipped by the framework). Ignored files: `_echo/tests-ignore.txt`, one glob per line (`*` also matches `/`);
without the file: *.md and _echo/*. Runs on a working tree with other uncommitted changes are not recorded.
Runs are kept in <git-common-dir>/echo-tests/runs.jsonl: local to the clone, shared by its worktrees; each with
its seconds, the load ({"cpu": u, "disk": u}) and the limit's multiplier.

Parallel: on a clean working tree, a run that would take over 30s (by the tests' last times, else their limits)
borrows free prepared slots (bundle slots, `slots reserve --detach`) at the same commit, splits the tests between
them and this folder and gives the slots back after. "tests": {"parallel": N} caps the slots (default 4, 0: off).
A killed run (budget) kills the adapters' whole process trees.

Adapters run the tests of one language or runner: `_echo/scripts/test-adapters/NAME.py`, from the repo root:
  NAME.py list              stdout: JSON [{"id": ID, "file": REPO_PATH, "tags": [TAG, ...]}, ...]
  NAME.py run IDS REPORT    IDS: a file, one ID per line. Writes REPORT: JSON {ID: {"result": "passed" | "failed"
                            | "skipped", "seconds": N}}. A test missing from the report did not run (an error).
                            Optional per test: "load": machine_load.between() over the test itself, in its
                            process; null: the adapter could not measure it (psutil missing). Without a load
                            the test's limit is not scaled.
Test ids are NAME:ID.
"""
import argparse
import fnmatch
import importlib.util
import json
import os
import shlex
import subprocess
import signal
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
ECHO = HERE.parent
ROOT = ECHO.parent
ADAPTERS = HERE / "test-adapters"

import machine_load  # noqa: E402

SPEED = ("fast", "medium", "slow", "very-slow")
LIMITS = {"fast": 1.5, "medium": 5.0, "slow": 15.0, "very-slow": 150.0}
PARALLEL = 4
PARALLEL_FROM = 30.0  # seconds a run would take before it borrows slots
TOO_SLOW, TIMEOUT = "too-slow", "timeout"
LOADS = ("cpu", "gpu", "disk")
LEVELS = ("low", "mid", "high")
DEFAULT_IGNORE = ("*.md", "_echo/*")
OK = ("passed", "skipped")
PIP_FAILED = "tests: pip could not install psutil"
NO_PSUTIL = "tests: psutil is missing"
DEPS = "python _echo/echo.py run tests deps"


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

    @property
    def speed(self) -> str:
        return next((t for t in SPEED if t in self.tags), "very-slow")

    def effective_tags(self) -> frozenset[str]:
        missing = {f"{load}-low" for load in LOADS if not any(f"{load}-{l}" in self.tags for l in LEVELS)}
        return self.tags | missing


def main_root() -> Path:
    first = git("worktree", "list", "--porcelain", check=False).splitlines()
    return Path(first[0].split(" ", 1)[1]) if first and first[0].startswith("worktree ") else ROOT


def settings() -> dict:
    """"tests" in _echo/config.json (the main checkout's: slots may not have it)."""
    for base in (main_root(), ROOT):
        p = base / "_echo" / "config.json"
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8-sig")).get("tests") or {}
            except ValueError:
                return {}
    return {}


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
                rec = {"test": tid, "commit": self.head, "result": r["result"], "seconds": r.get("seconds"), "at": at}
                if "multiplier" in r:
                    rec.update(load=r["load"], multiplier=r["multiplier"])
                f.write(json.dumps(rec) + "\n")


def select(tests: list[Test], tags: list[str], nots: list[str], task: bool, ids: list[str] = ()) -> list[Test]:
    files = task_files() if task else None
    unknown = set(ids) - {t.id for t in tests}
    if unknown:
        raise TestsError(f"no such tests: {', '.join(sorted(unknown))} (`run tests list` shows the ids)")
    out = []
    for t in tests:
        eff = t.effective_tags()
        if all(x in eff for x in tags) and not any(x in eff for x in nots) and (files is None or t.file in files) \
                and (not ids or t.id in ids):
            out.append(t)
    return out


def unclassified(tests: list[Test]) -> list[str]:
    return [f"{t.id} ({t.file}): {'; '.join(t.problems())}" for t in tests if t.problems()]


def kill_tree(p: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
    else:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            p.kill()
    p.wait()


class Run:
    """One `run`: its deadline (budget) and the limits; over the deadline every adapter still running is killed."""

    def __init__(self, budget: float | None, limits: dict[str, float], cap: float = machine_load.CAP):
        self.deadline = None if budget is None else time.monotonic() + budget
        self.limits = limits
        self.cap = cap
        self.over = threading.Event()

    def left(self) -> float | None:
        return None if self.deadline is None else max(0.0, self.deadline - time.monotonic())

    def call(self, folder: Path, adapter: str, tests: list[Test]) -> dict[str, dict]:
        """The adapter of `folder` on the tests; over the budget: killed, the tests it did not report time out."""
        got = {}
        if not self.over.is_set():
            with tempfile.TemporaryDirectory() as d:
                ids, report = Path(d) / "ids.txt", Path(d) / "report.json"
                ids.write_text("".join(t.local_id + "\n" for t in tests), encoding="utf-8")
                script = folder / ADAPTERS.relative_to(ROOT) / f"{adapter}.py"
                extra = {} if os.name == "nt" else {"start_new_session": True}
                p = subprocess.Popen([sys.executable, str(script), "run", str(ids), str(report)], cwd=folder, **extra)
                try:
                    p.wait(timeout=self.left())
                except subprocess.TimeoutExpired:
                    self.over.set()
                    kill_tree(p)
                try:
                    got = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}
                except ValueError:
                    got = {}
        out = {}
        for t in tests:
            r = got.get(t.local_id)
            if not (isinstance(r, dict) and r.get("result") in ("passed", "failed", "skipped")):
                out[t.id] = {"result": TIMEOUT if self.over.is_set() else "missing"}
                continue
            out[t.id] = self.judge(t, r)
        return out

    def judge(self, t: Test, r: dict) -> dict:
        """A passed test over limit x the load's multiplier is too-slow; over the bare limit only: under_load.
        Without a load, bare: no-psutil (the adapter reported null: tried, could not) or no-load (reported none)."""
        load = r["load"] if isinstance(r.get("load"), dict) else None
        m = machine_load.multiplier(load, self.cap)
        bare = {} if load else {"bare": "no-psutil" if "load" in r else "no-load"}
        r = {**r, "load": load, "multiplier": m, **bare}
        limit, seconds = self.limits.get(t.speed), r.get("seconds")
        if r["result"] == "passed" and limit is not None and isinstance(seconds, (int, float)) and seconds > limit:
            r["limit"] = limit
            if seconds > limit * m:
                r["result"] = TOO_SLOW
            else:
                r["under_load"] = True
        return r


def why_slow(r: dict) -> str:
    """(2.8s > 1.5s ...) for a too-slow or under-load result."""
    m, load = r.get("multiplier", 1.0), r.get("load") or {}
    if m <= 1:
        return f" ({r['seconds']:.1f}s > {r['limit']:g}s)"
    busy = f"cpu {load.get('cpu', 0):.0%}, disk {load.get('disk', 0):.0%}"
    sign = ">" if r["result"] == TOO_SLOW else "<="
    return f" ({r['seconds']:.1f}s {sign} {r['limit']:g}s x{m:g} = {r['limit'] * m:.1f}s; load {busy})"


def batches(tests: list[Test]) -> list[tuple[str, list[Test]]]:
    """Per adapter: the shared tests in one call; then every exclusive test alone."""
    shared, alone = {}, []
    for t in tests:
        if "exclusive" in t.tags:
            alone.append((t.adapter, [t]))
        else:
            shared.setdefault(t.adapter, []).append(t)
    return list(shared.items()) + alone


def estimate(t: Test, runs: "Runs", limits: dict[str, float]) -> float:
    """The test's last time, else its limit."""
    for rec in reversed(runs.by_test.get(t.id, [])):
        if isinstance(rec.get("seconds"), (int, float)):
            return float(rec["seconds"])
    return limits.get(t.speed) or LIMITS["very-slow"]


def split(tests: list[Test], n: int, cost) -> list[list[Test]]:
    """n parts of about the same time (the longest test first, into the part that has the least), in their order."""
    parts = [[] for _ in range(n)]
    load = [0.0] * n
    for t in sorted(tests, key=cost, reverse=True):
        i = load.index(min(load))
        parts[i].append(t)
        load[i] += cost(t)
    order = {t.id: i for i, t in enumerate(tests)}
    return [sorted(p, key=lambda t: order[t.id]) for p in parts if p]


def borrow(n: int) -> list[Path]:
    """Up to n free prepared slots at HEAD (bundle slots)."""
    if n < 1 or not (HERE / "slots.py").exists():
        return []
    head, got = git("rev-parse", "HEAD"), []
    for i in range(n):
        r = subprocess.run([sys.executable, str(ECHO / "echo.py"), "run", "slots", "reserve",
                            f"tests-{os.getpid()}-{i}", "--detach", head], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8")
        where = next((l.split(":", 1)[1].strip() for l in r.stdout.splitlines() if l.startswith("work only in:")), "")
        if r.returncode != 0 or not where:
            break
        got.append(Path(where))
    return got


def give_back(folders: list[Path]) -> None:
    for f in folders:
        subprocess.run([sys.executable, str(ECHO / "echo.py"), "run", "slots", "release", "--force"], cwd=f,
                       capture_output=True)


def execute(todo: list[Test], runs: "Runs", run: Run, clean: bool) -> dict[str, dict]:
    """The shared tests split between this folder and borrowed slots, in parallel; then the exclusive ones here."""
    shared = [t for t in todo if "exclusive" not in t.tags]
    alone = [t for t in todo if "exclusive" in t.tags]
    cost = lambda t: estimate(t, runs, run.limits)  # noqa: E731
    want = int(settings().get("parallel", PARALLEL)) if clean and sum(map(cost, shared)) > PARALLEL_FROM else 0
    extra = borrow(min(want, len(shared) - 1))
    results: dict[str, dict] = {}
    try:
        if extra:
            print(f"running in parallel: this folder and {len(extra)} slot(s)", flush=True)

        def part(folder: Path, tests: list[Test]) -> None:
            for adapter, group in batches(tests):
                results.update(run.call(folder, adapter, group))
        threads = [threading.Thread(target=part, args=(f, p))
                   for f, p in zip([ROOT, *extra], split(shared, 1 + len(extra), cost))]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
    finally:
        give_back(extra)
    for adapter, group in batches(alone):
        results.update(run.call(ROOT, adapter, group))
    return results


def cmd_list(tests: list[Test], runs: Runs) -> int:
    for t in tests:
        n = len(runs.by_test.get(t.id, []))
        problems = t.problems()
        mark = f"  UNCLASSIFIED: {'; '.join(problems)}" if problems else ""
        print(f"{t.id}  [{' '.join(sorted(t.tags))}]  {runs.state(t.id)}, {n} run{'s' * (n != 1)}{mark}")
    print(f"{len(tests)} test{'s' * (len(tests) != 1)}")
    return 0


def cmd_run(tests: list[Test], runs: Runs, force: bool, budget: float | None = None) -> int:
    bad = unclassified(tests)
    if bad:
        raise TestsError("tests without classification; tag them first:\n  " + "\n  ".join(bad))
    todo = [t for t in tests if force or not runs.proven(t.id)]
    if len(todo) < len(tests):
        print(f"{len(tests) - len(todo)} test(s) already passed on this code; not run again (--force runs them)")
    if not todo:
        return 0
    changed = dirty(runs.globs)
    cfg = settings()
    run = Run(budget, {**LIMITS, **(cfg.get("limits") or {})}, load_cap(cfg))
    results = execute(todo, runs, run, clean=not changed)
    bad = {tid: r for tid, r in results.items() if r["result"] not in OK}
    for tid, r in results.items():
        if r.get("under_load"):
            print(f"passed only under load: {tid}{why_slow(r)}")
    for tid, r in bad.items():
        print(f"{r['result']}: {tid}{why_slow(r) if r['result'] == TOO_SLOW else ''}")
    print(f"{len(results) - len(bad)} passed or skipped, {len(bad)} failed or not run")
    for line in unscaled(todo, results):
        print(line)
    if run.over.is_set():
        print(f"over budget: the run took longer than {budget:g}s and was killed")
        slowest = sorted(((r["seconds"], tid) for tid, r in results.items()
                          if isinstance(r.get("seconds"), (int, float))), reverse=True)[:10]
        if slowest:
            print("slowest: " + ", ".join(f"{tid} {sec:.1f}s" for sec, tid in slowest))
    if changed:
        print(f"not recorded: uncommitted changes ({', '.join(changed[:5])}{', ...' if len(changed) > 5 else ''}); "
              "commit and run again to prove these tests")
    else:
        runs.append({tid: r for tid, r in results.items() if r["result"] != TIMEOUT})
    return 3 if run.over.is_set() else 1 if bad else 0


def load_cap(cfg: dict) -> float:
    """"tests": {"load_cap": N}, a number >= 1; else the default, said once."""
    value = cfg.get("load_cap", machine_load.CAP)
    try:
        cap = float(value)
    except (TypeError, ValueError):
        cap = 0.0
    if cap < 1:
        print(f"tests.load_cap in _echo/config.json must be a number >= 1 (1: off), got {value!r}; using "
              f"{machine_load.CAP:g}")
        return machine_load.CAP
    return cap


def unscaled(tests: list[Test], results: dict[str, dict]) -> list[str]:
    """A line per reason on the passed tests (the ones a limit applies to) that kept bare limits: their adapter
    could not read the load (psutil missing; also a record in `problems`), or reports none."""
    out = []
    for why in ("no-psutil", "no-load"):
        bare = [t for t in tests if results.get(t.id, {}).get("result") == "passed"
                and results[t.id].get("bare") == why]
        if not bare:
            continue
        names = ", ".join(sorted({t.adapter for t in bare}))
        if why == "no-load":
            out.append(f"limits unscaled for {len(bare)} test(s): adapter {names} reports no load per test")
            continue
        text = (f"{NO_PSUTIL} for {sys.executable} (adapter {names}); speed limits are not scaled by the machine's "
                f"load (`{DEPS}` installs it)")
        record(NO_PSUTIL, text)
        out.append(f"limits unscaled for {len(bare)} test(s): {text[len('tests: '):]}")
    return out


def record(prefix: str, text: str) -> bool:
    """A record in `problems`, once while one with the same prefix is open; False without the problems bundle."""
    try:
        import problems
    except ImportError:
        return False
    if not any(p["text"].startswith(prefix) for p in problems.items()):
        problems.add(text, source="tests")
    return True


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
        print("tests without classification (speed: fast|medium|slow|very-slow; load: cpu|gpu|disk-low|mid|high):\n  "
              + "\n  ".join(errors))
        return 1
    return 0


def cmd_deps() -> int:
    """psutil for machine_load; when pip fails, a record in `problems` (once while it is open)."""
    if importlib.util.find_spec("psutil") is not None:
        return 0
    venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)  # pip refuses --user in a virtualenv
    cmd = [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
           *([] if venv else ["--user"]), "psutil"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        ok, why = r.returncode == 0, ((r.stderr or r.stdout).strip().splitlines() or [f"exit {r.returncode}"])[-1]
    except (OSError, subprocess.TimeoutExpired) as e:
        ok, why = False, str(e)
    if ok:
        print("tests: installed psutil (speed limits now scale with the machine's load)")
        return 0
    text = (f"{PIP_FAILED} ({why}); speed limits are not scaled by the machine's load until it is installed: "
            f"`{shlex.join(cmd)}`")
    if not record(PIP_FAILED, text):
        print(text, file=sys.stderr)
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
        s.add_argument("--id", dest="ids", action="append", default=[])
        if name == "run":
            s.add_argument("--force", action="store_true")
            s.add_argument("--budget", type=float)
    s = sub.add_parser("lint"); s.add_argument("--staged", action="store_true")
    sub.add_parser("deps")
    args = p.parse_args(argv)
    if args.cmd == "deps":
        return cmd_deps()
    try:
        tests = discover()
        if args.cmd == "lint":
            return cmd_lint(tests, args.staged)
        if not adapters():
            print(f"no test adapters in {ADAPTERS.relative_to(ROOT).as_posix()}/; install one (e.g. bundle "
                  "tests-dotnet) or write your own")
        nots = args.nots + [t for t in os.environ.get("ECHO_TESTS_NOT", "").split(",") if t.strip()]
        tests = select(tests, args.tag, nots, args.task, args.ids)
        runs = Runs(ignore_globs())
        if args.cmd == "list":
            return cmd_list(tests, runs)
        if args.cmd == "run":
            return cmd_run(tests, runs, args.force, args.budget)
        return cmd_check(tests, runs, argv[1:])
    except TestsError as e:
        print(f"tests: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
