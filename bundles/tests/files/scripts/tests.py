"""Tests: tags, runs, and proof that the code at HEAD passed them. Run through `python _echo/echo.py run tests ...`.

  list  [SELECT]            tests, their groups and tags, state on HEAD and number of runs
  groups [SELECT] [--all]   the cost of the selected tests' groups in their last runs (the costliest, --all: every one)
  run   [SELECT] [--force] [--budget SECONDS]
                            run the selected tests not yet passed on HEAD; exclusive ones alone, one by one, last.
                            --budget: the whole run's wall clock; over it the run is killed (exit code 3)
  check [SELECT]            every selected test is classified and passed on HEAD
  lint  [--staged]          every test is classified (only tests in staged files with --staged)

SELECT: --tag T (the test has every one), --not T (has none of them), --task (tests in files the current branch
changed since it left the dev branch: the task's tests), --id ID (only these tests, NAME:ID as `list` prints them). ECHO_TESTS_NOT=T,T adds `--not` for each (a pipeline that never runs
some speed, e.g. very-slow, sets it for the PR check).

Tags are the test framework's categories. Speed, exactly one: fast, medium, slow, very-slow. Each speed is a
limit on one test's time: fast 1.5s, medium 5s, slow 15s, very-slow 150s ("tests": {"limits": {...}} in
_echo/config.json changes them); a test over its limit fails (too-slow) even when it passed. Load, at most one level per
resource: cpu-, gpu-, disk- low|mid|high; none means low. perf: the test proves performance. exclusive: the test
runs alone. Other categories are allowed and ignored.

A test passed on HEAD when its latest run on a commit that differs from HEAD only in ignored files passed (or was
skipped by the framework). Ignored files: `_echo/tests-ignore.txt`, one glob per line (`*` also matches `/`);
without the file: *.md and _echo/*. Runs on a working tree with other uncommitted changes are not recorded.
Runs are kept in <git-common-dir>/echo-tests/runs.jsonl: local to the clone, shared by its worktrees.

Parallel: on a clean working tree, a run that would take over 30s (by the tests' last times, else their limits)
borrows free prepared slots (bundle slots, `slots reserve --detach`) at the same commit, splits the tests between
them and this folder and gives the slots back after. "tests": {"parallel": N} caps the slots (default 4, 0: off).
A killed run (budget) kills the adapters' whole process trees.

Groups: tests that share their preparation (a unittest class, a .NET fixture) are one group. A parallel run gives
whole groups to the parts, never part of one (exclusive tests are the exception: each runs alone). A test without a
group is its own. After a run the costliest groups that reported their wall time are printed with their cost: the wall
time against the sum of their tests' times; a group that also reports its setup (what its fixtures take once for all
its tests) is judged by that, else by the difference. Only a group whose tests all passed has a cost. `groups` shows
the last numbers, one per group, kept in <git-common-dir>/echo-tests/groups.json next to the runs; a rerun of fewer
tests than the group has updates only the setup.

Adapters run the tests of one language or runner: `_echo/scripts/test-adapters/NAME.py`, from the repo root:
  NAME.py list              stdout: JSON [{"id": ID, "file": REPO_PATH, "tags": [TAG, ...], "group": G}, ...]
                            group: optional, a name of the group inside the adapter
  NAME.py run IDS REPORT    IDS: a file, one ID per line. Writes REPORT: JSON {ID: {"result": "passed" | "failed"
                            | "skipped", "seconds": N}}. A test missing from the report did not run (an error).
                            The key "$groups" is optional: {GROUP: {"seconds": N, "setup": N}}, for each group the
                            call ran: its wall time in this call, and setup: what its fixtures took (optional). A
                            group run in several calls (an exclusive test is a call of its own) is summed.
Test ids are NAME:ID.
"""
import argparse
import fnmatch
import json
import math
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

SPEED = ("fast", "medium", "slow", "very-slow")
LIMITS = {"fast": 1.5, "medium": 5.0, "slow": 15.0, "very-slow": 150.0}
PARALLEL = 4
PARALLEL_FROM = 30.0  # seconds a run would take before it borrows slots
TOO_SLOW, TIMEOUT = "too-slow", "timeout"
LOADS = ("cpu", "gpu", "disk")
LEVELS = ("low", "mid", "high")
DEFAULT_IGNORE = ("*.md", "_echo/*")
OK = ("passed", "skipped")
GROUPS_KEY = "$groups"  # in an adapter's report: the groups' times
GROUP_SHOWN, GROUPS_SHOWN = 1.0, 10  # a run prints the costliest groups, those with this many seconds of preparation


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
    group: str = ""
    group_size: int = 1  # the tests the adapter lists in this test's group, selected or not

    @property
    def local_id(self) -> str:
        return self.id.split(":", 1)[1]

    @property
    def group_id(self) -> str:
        """NAME:GROUP; a test without a group is its own."""
        return f"{self.adapter}:{self.group}" if self.group else self.id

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
            tests += [Test(f"{a.stem}:{t['id']}", a.stem, t["file"], frozenset(t.get("tags", [])),
                           str(t.get("group") or "")) for t in items]
        except (ValueError, KeyError, TypeError) as e:
            raise TestsError(f"adapter {a.stem}: bad list output: {e}")
    sizes: dict[str, int] = {}
    for t in tests:
        sizes[t.group_id] = sizes.get(t.group_id, 0) + 1
    for t in tests:
        t.group_size = sizes[t.group_id]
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
        self.groups_path = self.path.with_name("groups.json")
        self.by_group: dict[str, dict] = {}  # the last cost of each group
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rec = json.loads(line)
                    self.by_test.setdefault(rec["test"], []).append(rec)
        self.by_group = self.read_groups()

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

    def read_groups(self) -> dict[str, dict]:
        try:
            got = json.loads(self.groups_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return got if isinstance(got, dict) else {}

    def keep_groups(self, costs: list[dict], sizes: dict[str, int] = {}) -> None:
        """One record per group, merged into what the file holds now (other runs write it too, in other slots) and
        replaced whole. A run of fewer tests than the group has (sizes) updates only the setup of a record."""
        if not costs:
            return
        kept = self.read_groups()
        for c in costs:
            old = kept.get(c["group"])
            if old and c["count"] < sizes.get(c["group"], c["count"]):
                c = {**old, "setup": old.get("setup") if c.get("setup") is None else c["setup"]}
            kept[c["group"]] = c
        self.by_group = kept
        self.groups_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.groups_path.with_name(f"groups.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(kept, indent=1), encoding="utf-8")
        for attempt in range(10):  # a reader holding the file open can refuse the replace for a moment (Windows)
            try:
                os.replace(tmp, self.groups_path)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.05)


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

    def __init__(self, budget: float | None, limits: dict[str, float]):
        self.deadline = None if budget is None else time.monotonic() + budget
        self.limits = limits
        self.over = threading.Event()

    def left(self) -> float | None:
        return None if self.deadline is None else max(0.0, self.deadline - time.monotonic())

    def call(self, folder: Path, adapter: str, tests: list[Test]) -> tuple[dict[str, dict], dict[str, dict]]:
        """The adapter of `folder` on the tests: (the tests' results, the groups' times by group id). Over the budget:
        killed, the tests it did not report time out."""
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
        walls = {}
        for g, w in (got.pop(GROUPS_KEY, None) or {}).items():
            if isinstance(w, dict) and isinstance(w.get("seconds"), (int, float)):
                walls[f"{adapter}:{g}"] = {"seconds": float(w["seconds"]),
                                           "setup": float(w["setup"]) if isinstance(w.get("setup"), (int, float))
                                           else None}
        out = {}
        for t in tests:
            r = got.get(t.local_id)
            if not (isinstance(r, dict) and r.get("result") in ("passed", "failed", "skipped")):
                out[t.id] = {"result": TIMEOUT if self.over.is_set() else "missing"}
                continue
            limit, seconds = self.limits.get(t.speed), r.get("seconds")
            if r["result"] == "passed" and limit is not None and isinstance(seconds, (int, float)) and seconds > limit:
                r = {**r, "result": TOO_SLOW, "limit": limit}
            out[t.id] = r
        return out, walls


def batches(tests: list[Test]) -> list[tuple[str, list[Test]]]:
    """Per adapter: the shared tests in one call; then every exclusive test alone."""
    shared, alone = {}, []
    for t in tests:
        if "exclusive" in t.tags:
            alone.append((t.adapter, [t]))
        else:
            shared.setdefault(t.adapter, []).append(t)
    return list(shared.items()) + alone


def by_group(tests: list[Test]) -> list[list[Test]]:
    """The tests in their groups, in the order of the first test of each."""
    groups: dict[str, list[Test]] = {}
    for t in tests:
        groups.setdefault(t.group_id, []).append(t)
    return list(groups.values())


def estimate(t: Test, runs: "Runs", limits: dict[str, float]) -> float:
    """The test's last time, else its limit."""
    for rec in reversed(runs.by_test.get(t.id, [])):
        if isinstance(rec.get("seconds"), (int, float)):
            return float(rec["seconds"])
    return limits.get(t.speed) or LIMITS["very-slow"]


def preparation(c: dict) -> float:
    """What a group costs once for all its tests: its setup, else its wall time beyond its tests'."""
    return float(c["setup"]) if c.get("setup") is not None else max(0.0, c["wall"] - c["tests"])


def overhead(t: Test, runs: "Runs") -> float:
    """What the group of the test cost to prepare in its last run (0: unknown)."""
    c = runs.by_group.get(t.group_id)
    return preparation(c) if c else 0.0


def split(tests: list[Test], n: int, cost) -> list[list[Test]]:
    """n parts of about the same time (the longest group first, into the part that has the least), in their order.
    A group goes whole into one part; cost(group) is its time."""
    parts = [[] for _ in range(n)]
    load = [0.0] * n
    for g in sorted(by_group(tests), key=cost, reverse=True):
        i = load.index(min(load))
        parts[i] += g
        load[i] += cost(g)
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


def add_walls(into: dict[str, dict], more: dict[str, dict]) -> None:
    """A group run in several calls (an exclusive test is a call of its own) costs the sum of them."""
    for g, w in more.items():
        old = into.get(g)
        if old is None:
            into[g] = dict(w)
            continue
        old["seconds"] += w["seconds"]
        if w["setup"] is not None:
            old["setup"] = w["setup"] + (old["setup"] or 0.0)


def execute(todo: list[Test], runs: "Runs", run: Run,
            clean: bool) -> tuple[dict[str, dict], dict[str, dict]]:
    """The shared tests split between this folder and borrowed slots, in parallel; then the exclusive ones here.
    Returns the results and the groups' times."""
    shared = [t for t in todo if "exclusive" not in t.tags]
    alone = [t for t in todo if "exclusive" in t.tags]
    cost = lambda g: sum(estimate(t, runs, run.limits) for t in g) + overhead(g[0], runs)  # noqa: E731
    groups = by_group(shared)
    total, longest = sum(map(cost, groups)), max(map(cost, groups), default=0.0)
    want = int(settings().get("parallel", PARALLEL)) if clean and total > PARALLEL_FROM else 0
    # a part is worth a slot only while the longest group leaves room for it
    extra = borrow(min(want, len(groups) - 1, math.ceil(total / longest) - 1 if longest else 0))
    results: dict[str, dict] = {}
    walls: dict[str, dict] = {}
    lock = threading.Lock()

    def took(got: tuple[dict[str, dict], dict[str, dict]]) -> None:
        with lock:
            results.update(got[0])
            add_walls(walls, got[1])
    try:
        if extra:
            print(f"running in parallel: this folder and {len(extra)} slot(s)", flush=True)

        def part(folder: Path, tests: list[Test]) -> None:
            for adapter, group in batches(tests):
                took(run.call(folder, adapter, group))
        threads = [threading.Thread(target=part, args=(f, p))
                   for f, p in zip([ROOT, *extra], split(shared, 1 + len(extra), cost))]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
    finally:
        give_back(extra)
    for adapter, group in batches(alone):
        took(run.call(ROOT, adapter, group))
    return results, walls


def group_costs(results: dict[str, dict], tests: list[Test], walls: dict[str, dict]) -> list[dict]:
    """The cost of each group that reported its times and whose tests of this run all passed (a broken group's wall
    time is not its cost): {group, wall, tests (the sum of the tests' times), count, setup (None: not reported)}."""
    members: dict[str, list[Test]] = {}
    for t in tests:
        members.setdefault(t.group_id, []).append(t)
    costs = []
    for g, w in walls.items():
        ts = members.get(g, [])
        rs = [results.get(t.id) or {} for t in ts]
        if not ts or any(r.get("result") not in OK or not isinstance(r.get("seconds"), (int, float)) for r in rs):
            continue
        costs.append({"group": g, "wall": round(w["seconds"], 3), "tests": round(sum(r["seconds"] for r in rs), 3),
                      "count": len(ts), "setup": None if w["setup"] is None else round(w["setup"], 3)})
    return costs


def cost_line(c: dict) -> str:
    n = f"{c['count']} test{'s' * (c['count'] != 1)}"
    prep = f"{c['setup']:.1f}s setup" if c.get("setup") is not None else f"{preparation(c):.1f}s overhead"
    return f"{c['group']}: {c['wall']:.1f}s wall, {c['tests']:.1f}s in its {n}, {prep}"


def costliest(costs: list[dict], every: bool = False) -> list[dict]:
    """The groups worth a line: the most to prepare first, the top GROUPS_SHOWN with GROUP_SHOWN seconds or more."""
    ordered = sorted(costs, key=preparation, reverse=True)
    return ordered if every else [c for c in ordered if preparation(c) >= GROUP_SHOWN][:GROUPS_SHOWN]


def print_costs(costs: list[dict], header: bool = True, every: bool = False) -> None:
    shown = costliest(costs, every)
    if shown and header:
        print("groups' cost (wall time against the sum of the tests' times):")
    for c in shown:
        print(("  " if header else "") + cost_line(c))


def cmd_groups(tests: list[Test], runs: Runs, every: bool = False) -> int:
    known = {t.group_id: runs.by_group[t.group_id] for t in tests if t.group_id in runs.by_group}
    print_costs(list(known.values()), header=False, every=every)
    if not costliest(list(known.values()), every):
        print("no group cost worth a line for these tests (a group reports its times after a run; --all shows "
              "every one)", file=sys.stderr)
    return 0


def cmd_list(tests: list[Test], runs: Runs) -> int:
    for t in tests:
        n = len(runs.by_test.get(t.id, []))
        problems = t.problems()
        mark = f"  UNCLASSIFIED: {'; '.join(problems)}" if problems else ""
        group = f"group {t.group}  " if t.group else ""
        print(f"{t.id}  [{' '.join(sorted(t.tags))}]  {group}{runs.state(t.id)}, {n} run{'s' * (n != 1)}{mark}")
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
    run = Run(budget, {**LIMITS, **(settings().get("limits") or {})})
    results, walls = execute(todo, runs, run, clean=not changed)
    bad = {tid: r for tid, r in results.items() if r["result"] not in OK}
    for tid, r in bad.items():
        why = f" ({r['seconds']:.1f}s > {r['limit']:g}s)" if r["result"] == TOO_SLOW else ""
        print(f"{r['result']}: {tid}{why}")
    print(f"{len(results) - len(bad)} passed or skipped, {len(bad)} failed or not run")
    costs = group_costs(results, todo, walls)
    print_costs(costs)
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
        runs.keep_groups(costs, {t.group_id: t.group_size for t in todo})
    return 3 if run.over.is_set() else 1 if bad else 0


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


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    p = argparse.ArgumentParser(prog="tests", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("list", "groups", "run", "check"):
        s = sub.add_parser(name)
        if name == "groups":
            s.add_argument("--all", action="store_true")
        s.add_argument("--tag", action="append", default=[])
        s.add_argument("--not", dest="nots", action="append", default=[])
        s.add_argument("--task", action="store_true")
        s.add_argument("--id", dest="ids", action="append", default=[])
        if name == "run":
            s.add_argument("--force", action="store_true")
            s.add_argument("--budget", type=float)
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
        tests = select(tests, args.tag, nots, args.task, args.ids)
        runs = Runs(ignore_globs())
        if args.cmd == "list":
            return cmd_list(tests, runs)
        if args.cmd == "groups":
            return cmd_groups(tests, runs, args.all)
        if args.cmd == "run":
            return cmd_run(tests, runs, args.force, args.budget)
        return cmd_check(tests, runs, argv[1:])
    except TestsError as e:
        print(f"tests: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
