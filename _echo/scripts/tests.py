"""Tests: tags, runs, and proof that the code at HEAD passed them. Run through `python _echo/echo.py run tests ...`.

  list  [SELECT] [--json] [--branch B]
                            tests, their measured speed and its median, tags, group, state on HEAD, number of runs
                            (of them filler: N), actuality on B (default: the dev branch), and their last run with
                            its commit (--json: last_run, last_commit, last_result, last_filler)
  run   [SELECT] [--force] [--budget SECONDS] [--fill] [--seed N] [--branch B]
                            run the selected tests not yet passed on HEAD; the exclusive pass last, a whole group
                            together when a member is exclusive. --budget: the whole run's wall clock; over it the
                            run is killed (exit code 3). --fill: the time left after them is filled (Filler below;
                            --seed N repeats its order).
                            --branch: whose actuality the run sets (default: the current branch)
  merged BRANCH --into INTO [--conflicts]
                            BRANCH was merged into INTO: INTO takes each test's highest actuality; into the dev
                            branch every test not run in BRANCH then loses 0.1 (0.2 --conflicts), floor 0; run it
                            in the clone where BRANCH's tests ran; again for the same merge: nothing changes
  check [SELECT]            every selected test is classified and passed on HEAD
  lint  [--staged]          every test is classified and has no speed tag (only tests in staged files with --staged)
  deps                      install psutil for the load below (pip, user site), run on echo:bundles-changed;
                            when pip fails, a record in `problems` and limits work unscaled

SELECT: --tag T (the test has every one), --not T (has none of them), --task (tests in files the current branch
changed since it left its base, the dev branch by default: the task's tests), --id ID (only these tests, NAME:ID as
`list` prints them).
ECHO_TESTS_NOT=T,T adds `--not` for each (a pipeline that never runs some speed, e.g. very-slow, sets it for the PR
check). A speed selects by the measured speed below. --unmeasured: only the tests without a measured run, each with
the very-slow limit (a fresh clone measures them once); a selection that leaves unmeasured tests out (they count as
very-slow) says how many.

Tags are the test framework's categories. Speed is measured, never tagged: fast, medium, slow, very-slow, each a
limit on one test's time: fast 1.5s, medium 5s, slow 15s, very-slow 150s ("tests": {"limits": {...}} in
_echo/config.json changes them). A test's speed is the first whose limit holds the median of its last 5
load-adjusted times (seconds / the load's multiplier, 1 for runs without one, of runs that passed or were too-slow)
in runs.jsonl; of an even count the lower middle one, so one outlier never moves a test. A test without such a run
is new: it runs with the very-slow limit and that run gives its speed; until then it selects as very-slow, but as
one of the task's own tests (--task) or with --unmeasured it has no speed, so `--not very-slow` runs it only there.
The runs, so the speeds, are local to the clone: another clone measures its own, a fresh one starts with every test
new (`run --unmeasured` measures them). A speed tag in a source is ignored; `lint` refuses it and `list` marks it. A
passed test fails (too-slow; one such run can be noise: run it again) only over the limit of the next slower speed,
at most 4 x its own (slow: 60s): headroom, as the speed tags had, so a run under load near its limit is no red
(very-slow and new tests: 150s); every run counts in the median. When the median with this run puts it in a slower
speed it passes and moves there, and on a recorded run echo makes a draft task "make test ID faster" with the commit
(bundle tasks; one while it is not finished, under an OS lock on faster.lock next to runs.jsonl; when it cannot be
made the output says to add it by hand). `check` lists the tests that moved in runs of the branch's commits. The
limit grows with the machine's load by others while the test ran, when its adapter reports that load
(scripts/machine_load.py: CPU and disk busy share u, from psutil counters read when the test starts and ends, its
own CPU time left out): too-slow only over limit x min(cap, 1 / (1 - u)), cap 5 ("tests": {"load_cap": N}, 1: off);
a run keeping every core busy gets the cap. The output names a test that passed only thanks to that, and the tests
whose limits were not scaled (psutil missing, or an adapter that reports no load, e.g. dotnet). On a quiet machine
the multiplier is 1, so a test really over its limit fails there; a test that is too slow but always runs under load
is not caught (runs.jsonl keeps the data). Load tags, at most one level per resource: cpu-, gpu-, disk-
low|mid|high; none means low. perf: the test proves performance. exclusive: the test runs alone. Other categories
are allowed and ignored.

A test passed on HEAD when its latest run on a commit that differs from HEAD only in ignored files passed (or was
skipped by the framework). Ignored files: `_echo/tests-ignore.txt`, one glob per line (`*` also matches `/`);
without the file: *.md and _echo/*. Runs on a working tree with other uncommitted changes are not recorded.
Runs are kept in <git-common-dir>/echo-tests/runs.jsonl: local to the clone, shared by its worktrees; each with
its seconds, the load ({"cpu": u, "disk": u}) and the limit's multiplier.

Groups: tests the framework runs with one preparation (a unittest class, an NUnit/xUnit fixture). The adapter's
list may report a test's "group"; without it each test is its own group. A parallel run hands whole groups to
parts, never part of a group; a group with an exclusive member runs in the exclusive pass, whole, after the parts.
A group's cost survives the run: `runs.jsonl` keeps a record without a "test" key (its wall time and the sum of its
tests' times, by commit), and a group's last wall time weighs it in the next split (max of its tests' times and its
wall). After a run each measured group's cost is printed: wall time and its tests' sum, the ratio when the tests
took 0.5s or more; an adapter that reports no wall time (`_groups`) has no numbers and no line. The wall times share
the load of the run itself (its parallel parts included), so they are comparable within one quiet run.

Parallel: on a clean working tree, a run that would take over 30s (by the tests' last times, else their limits)
borrows free prepared slots (bundle slots, `slots reserve --detach`) at the same commit, splits the groups between
them and this folder and gives the slots back after. "tests": {"parallel": N} caps the slots (default 4, 0: off).
A killed run (budget) kills the adapters' whole process trees.

Actuality: a number 0..1 per test and branch (no value: 0), in actuality.json next to runs.jsonl, local to the
clone (disposable: without it every test has 0). A recorded run that finished a test (passed, failed, too-slow,
skipped by the framework) sets it to 1 on the current branch, and says so; so does a selected test not run again
because it passed on this code. A test the budget killed, a run not recorded (uncommitted changes) and a run on a
detached HEAD without --branch change nothing. `merged` is called by whoever merges (a squash merge leaves no
ancestry to read), in the clone where BRANCH's tests ran: another clone has not seen them, so every test would
decay. INTO takes the max per test. Only a merge into the dev branch decays: every test of the dev branch not run in
BRANCH (finished on it, or on a branch merged into it; a merge of the dev branch itself brings values, not runs)
loses 0.1, 0.2 when the merge had conflicts. BRANCH (but the dev branch) then hands over its values and runs and
keeps only the mark of the merge, with its tip: the same merge again (a retry) changes nothing; a run on BRANCH
after it starts anew.

Filler (`run --fill`, needs --budget): after the selected tests the time the budget left is filled, but only on a
clean tree, when the selected tests passed within the budget (else `filler skipped: WHY`). Pool: every test but the
selected ones, the very-slow and unmeasured ones, those --not (and ECHO_TESTS_NOT) excludes, and those passed on
this code. Pick: the lowest actuality on the dev branch that fits (ties at random); then other tests of its group,
lowest first, while the group takes at most 50% of the time left when it was picked; then the lowest that fits
outside the groups picked so far, and so on; when no other group fits, the rest takes the lowest left, whatever
their group (times: their last, else their limits). Never fewer than 3: when they do not fit, the window grows for
them (to the sum of the picks' allowed times). They run shuffled (the groups, whole, in random order, the tests
inside too; --seed repeats an order). A filler test over its limit is too-slow, as anywhere; one the window kills is
not recorded. Filler outcomes never change the exit code, and a filler record (key "filler") proves nothing and
fails nothing for `check`: it gives the test's time and actuality only. Each outcome is one line:
  filler failed: ID at COMMIT; draft task #N: fix test ID
  filler missing: ID at COMMIT; draft task #N: fix test ID       (the adapter did not report it)
  filler order-dependent: ID at COMMIT; draft task #N: test ID leaks state
                            (failed in the shuffle, passed run alone right after; that rerun is not recorded)
  filler too-slow: ID at COMMIT (...)
  filler killed by the window, not recorded: ID
A draft is not made twice while one with its title is open: the line then ends `draft task #N: TITLE (already
open)`; without a task (no tasks bundle, an error) it ends `; no draft task (WHY): add it by hand, ...`.

Adapters run the tests of one language or runner: `_echo/scripts/test-adapters/NAME.py`, from the repo root:
  NAME.py list              stdout: JSON [{"id": ID, "file": REPO_PATH, "tags": [TAG, ...], "group": GROUP}, ...]
                            (group optional: the tests the framework prepares together)
  NAME.py run IDS REPORT    IDS: a file, one ID per line, run in that order where the framework allows (a
                            group's tests together; groups in parallel may overlap). Writes REPORT: JSON
                            {ID: {"result": "passed" | "failed" | "skipped", "seconds": N}, "_groups": {GROUP:
                            SECONDS}} (_groups optional: each group's wall time; a group without it has no cost
                            line). A test missing from the report did not run (an error).
                            Optional per test: "load": machine_load.between() over the test itself, in its
                            process; null: the adapter could not measure it (psutil missing). Without a load
                            the test's limit is not scaled.
Test ids are NAME:ID.
"""
import argparse
import contextlib
import fnmatch
import importlib.util
import json
import math
import os
import random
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
RECENT = 5  # a test's speed: the median of its last RECENT load-adjusted times
MEASURED = ("passed", "too-slow")  # results whose seconds measure the test
LIMITS = {"fast": 1.5, "medium": 5.0, "slow": 15.0, "very-slow": 150.0}
PARALLEL = 4
PARALLEL_FROM = 30.0  # seconds a run would take before it borrows slots
TOO_SLOW, TIMEOUT = "too-slow", "timeout"
HEADROOM = 4  # a run is too-slow over the next speed's limit, at most this times its own
RATIO_FROM = 0.5  # a group's ratio (wall / its tests' sum) is printed only when the tests took this long
LOADS = ("cpu", "gpu", "disk")
LEVELS = ("low", "mid", "high")
DEFAULT_IGNORE = ("*.md", "_echo/*")
OK = ("passed", "skipped")
PIP_FAILED = "tests: pip could not install psutil"
NO_PSUTIL = "tests: psutil is missing"
DEPS = "python _echo/echo.py run tests deps"
FASTER = "make test {} faster"
FIX = "fix test {}"  # a filler test failed: its draft
LEAKS = "test {} leaks state"  # a filler test failed in the shuffle and passed alone: its draft
FINISHED = ("passed", "failed", "skipped", TOO_SLOW)  # a run that ended with these sets the test's actuality to 1
FILL_MIN = 3  # the filler never runs fewer tests: the window grows for them
GROUP_SHARE = 0.5  # a picked test's group gets at most this share of the time left
DECAY, DECAY_CONFLICTS = 0.1, 0.2  # a merge into the dev branch: what each test not run in it loses
FASTER_TIER = "middle"  # the draft task's model tier (`"tiers"` in _echo/config.json)


class TestsError(Exception):
    pass


def git(*args: str, check: bool = True) -> str:
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if check and r.returncode != 0:
        raise TestsError(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def lines_of(out: str) -> list[str]:
    return [l for l in out.splitlines() if l]


def number(value) -> float | None:
    """A finite number, or None: JSON `true` is not a time and NaN is not a measurement."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


@dataclass
class Speed:
    """A test's measured speed: name None while it is new (no measured run); the median and how many runs."""
    name: str | None = None
    median: float | None = None
    runs: int = 0

    def text(self) -> str:
        if self.name is None:
            return "new (no time yet)"
        return f"{self.name} ({self.median:.2f}s, median of {self.runs})"


@dataclass
class Test:
    """`tags`: the source's categories but speed; `speed_tags`: the speed tags the source still has (ignored)."""
    id: str
    adapter: str
    file: str
    tags: frozenset[str]
    speed: Speed | None = None
    group: str | None = None

    def __post_init__(self):
        self.speed_tags = frozenset(t for t in self.tags if t in SPEED)
        self.tags = self.tags - self.speed_tags
        self.speed = self.speed or Speed()

    @property
    def local_id(self) -> str:
        return self.id.split(":", 1)[1]

    @property
    def group_name(self) -> str:
        """The group it runs in, as its adapter names it; without one its own: its id there."""
        return self.group or self.local_id

    @property
    def group_key(self) -> tuple[str, str]:
        return self.adapter, self.group_name

    def problems(self) -> list[str]:
        out = []
        for load in LOADS:
            levels = [f"{load}-{l}" for l in LEVELS if f"{load}-{l}" in self.tags]
            if len(levels) > 1:
                out.append(f"several {load} levels: {', '.join(levels)}")
        return out

    def lint(self) -> list[str]:
        """problems() and a speed tag in the source."""
        speed = sorted(self.speed_tags, key=SPEED.index)
        return self.problems() + ([f"speed tag {', '.join(speed)}: speed is measured from the test's runs, never "
                                   "tagged; remove it"] if speed else [])

    def limit(self, limits: dict[str, float]) -> float:
        """The limit of its speed; a new test's: very-slow."""
        return limits.get(self.speed.name or "very-slow") or LIMITS["very-slow"]

    def allowed(self, limits: dict[str, float]) -> float:
        """Over this a passed run is too-slow: the limit of the next slower speed, at most HEADROOM x its own (a
        measured speed sits close to its median, so load noise must not make it red); very-slow and new: its own."""
        if not self.speed.name or self.speed.name == SPEED[-1]:
            return self.limit(limits)
        name = SPEED[SPEED.index(self.speed.name) + 1]
        return min(limits.get(name) or LIMITS[name], HEADROOM * self.limit(limits))

    def effective_tags(self, own: bool = False) -> frozenset[str]:
        """Its tags, load levels low by default and its speed; a new test counts as very-slow (its limit) unless it
        is the task's own test (own), so `--not very-slow` never runs an unmeasured test outside its task."""
        missing = {f"{load}-low" for load in LOADS if not any(f"{load}-{l}" in self.tags for l in LEVELS)}
        speed = self.speed.name or ("very-slow" if not own else None)
        return self.tags | missing | ({speed} if speed else set())


def speed_of(seconds: float, limits: dict[str, float]) -> str:
    """The first speed whose limit holds these seconds; over every limit: very-slow."""
    return next((s for s in SPEED if seconds <= limits.get(s, LIMITS[s])), "very-slow")


def adjusted(rec: dict) -> float | None:
    """A run's load-adjusted seconds (seconds / its multiplier), when it measured the test."""
    seconds, m = rec.get("seconds"), rec.get("multiplier") or 1.0
    if rec.get("result") not in MEASURED or not isinstance(seconds, (int, float)):
        return None
    return seconds / max(float(m), 1.0)


def measure(records: list[dict], limits: dict[str, float]) -> Speed:
    """The speed of the median of the last RECENT measured runs; of an even count the lower middle one, so one
    outlier never moves a test (1s and 10s: 1s)."""
    times = sorted([a for a in map(adjusted, records) if a is not None][-RECENT:])
    if not times:
        return Speed()
    median = times[(len(times) - 1) // 2]
    return Speed(speed_of(median, limits), round(median, 3), len(times))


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
                           group=str(t["group"]) if t.get("group") else None) for t in items]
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


def fork_point() -> str:
    """Where the current branch left its base (ECHO_PR_BASE: another base; the dev branch by default)."""
    import pr
    explicit = os.environ.get("ECHO_PR_BASE")
    try:
        b = explicit or pr.base(ROOT, fetch=False)
        mb = git("merge-base", b, "HEAD", check=False)
        if not mb and not explicit:  # origin/<dev> was not fetched (a narrow clone): fetch it once, then retry
            b = pr.base(ROOT)
            mb = git("merge-base", b, "HEAD", check=False)
    except pr.PrError as e:
        raise TestsError(str(e))
    if not mb:
        raise TestsError(f"cannot find where this branch left {b}: fetch it")
    return mb


def task_files() -> set[str]:
    return set(lines_of(git("diff", "--name-only", fork_point(), "HEAD")))


def moved_here(tests: list[Test], runs: "Runs") -> list[str]:
    """The tests that moved to a slower speed in runs of this branch's commits (since it left its base)."""
    mb = fork_point()
    if not mb:
        return []
    mine = set(lines_of(git("rev-list", f"{mb}..HEAD", check=False)))
    return [f"  {t.id}: {rec['moved']} -> {rec['speed']} at {rec['commit'][:10]}" for t in tests
            for rec in runs.by_test.get(t.id, []) if rec.get("moved") and rec["commit"] in mine]


def journal() -> Path:
    """<git-common-dir>/echo-tests: the runs and the actuality, local to the clone, shared by its worktrees."""
    return Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")) / "echo-tests"


def current_branch() -> str | None:
    """The checked-out branch; None on a detached HEAD (a borrowed slot)."""
    return git("symbolic-ref", "--short", "-q", "HEAD", check=False) or None


def dev_branch() -> str:
    import pr
    try:
        return pr.project_branch(ROOT, "dev")
    except pr.PrError as e:
        raise TestsError(str(e))


def branch_name(name: str) -> str:
    """A branch as the actuality keys it: origin/dev and refs/heads/dev are dev."""
    for prefix in ("refs/heads/", "refs/remotes/origin/", "origin/"):
        if name.startswith(prefix):
            return name[len(prefix):]
    return name


class Actuality:
    """Each test's actuality per branch, 0..1 (no value: 0), in actuality.json next to runs.jsonl:
    {BRANCH: {"tests": {ID: N}, "ran": [ID, ...], "merged": [{"into": B, "tip": COMMIT}, ...]}}. "ran": the tests
    that finished a run on the branch, or on a branch merged into it: what ran in its PR. A merge of the dev branch
    itself brings values, not runs. A merged branch hands its values and runs to INTO and keeps only a mark per
    merge, so the same merge again (same INTO and tip, a retry) changes nothing; a new run on it starts a new PR.
    Disposable: without the file every test has 0. Changed under an OS lock: runs in several slots of the clone
    write it."""

    def __init__(self, folder: Path):
        self.path, self.lock = folder / "actuality.json", folder / "actuality.lock"

    def read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def entry(data: dict, branch: str) -> dict:
        """The branch's entry in `data`, cleaned (values a number 0..1, ran a list of ids) and put back."""
        e = data.get(branch) if isinstance(data.get(branch), dict) else {}
        tests = e.get("tests") if isinstance(e.get("tests"), dict) else {}
        ran = e.get("ran") if isinstance(e.get("ran"), list) else []
        marks = [m for m in e["merged"] if isinstance(m, dict) and isinstance(m.get("into"), str)] \
            if isinstance(e.get("merged"), list) else []
        data[branch] = e = {"tests": {k: min(1.0, max(0.0, v)) for k, v in tests.items() if number(v) is not None},
                            "ran": [x for x in ran if isinstance(x, str)], **({"merged": marks} if marks else {})}
        return e

    def of(self, branch: str) -> dict[str, float]:
        return self.entry(self.read(), branch)["tests"]

    def write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)

    def finished(self, branch: str, ids: list[str]) -> None:
        """These tests finished a run on the branch: actuality 1, and they ran in its PR."""
        if not ids:
            return
        with locked(self.lock):
            data = self.read()
            e = self.entry(data, branch)
            e["tests"].update({i: 1.0 for i in ids})
            e["ran"] = sorted({*e["ran"], *ids})
            e.pop("merged", None)  # runs after a merge: a new PR
            self.write(data)

    def merged(self, branch: str, into: str, decay: float | None, from_dev: bool, tip: str | None = None) -> int | None:
        """`into` takes the max of each test; then, decay given (a merge into the dev branch), each test of `into`
        not run in `branch` loses it (floor 0). The branch (not the dev branch: it merges into many) then keeps only
        the marks of its merges. How many tests lost; None: this merge was already counted (a mark with the same
        into and the same tip, or one of them unknown), nothing changed."""
        with locked(self.lock):
            data = self.read()
            src, dst = self.entry(data, branch), self.entry(data, into)
            marks = src.get("merged", [])
            if not from_dev and any(m["into"] == into and (tip is None or m.get("tip") in (None, tip)) for m in marks):
                return None
            for t, v in src["tests"].items():
                dst["tests"][t] = max(dst["tests"].get(t, 0.0), v)
            lost = 0
            if decay:
                ran = set(src["ran"])
                for t, v in dst["tests"].items():
                    if t not in ran and v > 0:
                        dst["tests"][t] = round(max(0.0, v - decay), 3)
                        lost += 1
            elif not from_dev:
                dst["ran"] = sorted({*dst["ran"], *src["ran"]})
            if not from_dev:
                data[branch] = {"tests": {}, "ran": [], "merged": [*marks, {"into": into, "tip": tip}]}
            self.write(data)
            return lost


def pick_filler(pool: list[Test], actuality: dict[str, float], cost, window: float, rng: random.Random,
                usable=lambda t: True) -> list[Test]:
    """The filler's tests, in pick order: the lowest actuality that fits the window (ties in random order); then
    other tests of its group, lowest first, while the group takes at most GROUP_SHARE of the time left when it was
    picked; then the lowest that fits outside the groups picked so far, and so on. When no other group fits, the
    rest of the window takes the lowest tests left, whatever their group. Never fewer than FILL_MIN: when nothing
    fits, the lowest are taken anyway (the caller grows the window). usable: asked once per test, only of tests
    the pick reaches (a costly check, e.g. passed on this code, stays off the rest of a big suite)."""
    order = list(pool)
    known: dict[str, bool] = {}

    def ok(t: Test) -> bool:
        if t.id not in known:
            known[t.id] = bool(usable(t))
        return known[t.id]

    rng.shuffle(order)
    order.sort(key=lambda t: actuality.get(t.id, 0.0))
    picked: list[Test] = []
    ids: set[str] = set()
    spent, groups = 0.0, set()

    def fits(t: Test) -> bool:
        return spent + cost(t) <= window

    def take(t: Test) -> None:
        nonlocal spent
        picked.append(t)
        ids.add(t.id)
        spent += cost(t)

    while True:
        fresh = [t for t in order if t.group_key not in groups]
        first = next((t for t in fresh if fits(t) and ok(t)), None) or \
            (next((t for t in fresh if ok(t)), None) if len(picked) < FILL_MIN else None)
        if first is None:
            break
        groups.add(first.group_key)
        share, used = GROUP_SHARE * max(0.0, window - spent), cost(first)
        take(first)
        for t in order:
            if t.group_key == first.group_key and t.id not in ids and used + cost(t) <= share and fits(t) \
                    and ok(t):
                used += cost(t)
                take(t)
    for t in order:
        if t.id not in ids and (fits(t) or len(picked) < FILL_MIN) and ok(t):
            take(t)
    return picked


def shuffled(tests: list[Test], rng: random.Random) -> list[Test]:
    """The groups in random order, each whole, its tests in random order."""
    units = group_units(tests)
    rng.shuffle(units)
    for u in units:
        rng.shuffle(u)
    return [t for u in units for t in u]


class Runs:
    """The run journal and what it proves about HEAD. Besides a test's runs it keeps each group's records (no
    "test" key: the group's wall time and the sum of its tests' times, by commit), so a group's cost survives the
    run that measured it. It may hold records of other kinds; those are ignored."""

    def __init__(self, globs: list[str]):
        self.path = journal() / "runs.jsonl"
        self.globs = globs
        self.head = git("rev-parse", "HEAD")
        self.by_test: dict[str, list[dict]] = {}
        self.by_group: dict[tuple[str, str], list[dict]] = {}
        self._same: dict[str, bool] = {self.head: True}
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                if not rec.get("test"):
                    self.by_group.setdefault((rec.get("adapter", ""), rec.get("group", "")), []).append(rec)
                    continue
                self.by_test.setdefault(rec["test"], []).append(rec)

    def wall(self, adapter: str, group: str) -> float:
        """The group's last recorded wall time; 0 when no run measured one."""
        for rec in reversed(self.by_group.get((adapter, group), [])):
            wall = number(rec.get("wall"))
            if wall is not None:
                return wall
        return 0.0

    def same_code(self, commit: str) -> bool:
        if commit not in self._same:
            r = subprocess.run(["git", "diff", "--name-only", commit, self.head], cwd=ROOT, capture_output=True,
                               text=True, encoding="utf-8")
            self._same[commit] = r.returncode == 0 and all(ignored(f, self.globs) for f in lines_of(r.stdout))
        return self._same[commit]

    def state(self, test_id: str) -> str:
        """passed / skipped / failed / missing on HEAD; stale: runs only on other code; never: no runs. A filler
        run (its record has "filler") proves nothing and fails nothing: only its time and actuality count."""
        runs = [rec for rec in self.by_test.get(test_id, []) if not rec.get("filler")]
        for rec in reversed(runs):
            if self.same_code(rec["commit"]):
                return rec["result"]
        return "stale" if runs else "never"

    def proven(self, test_id: str) -> bool:
        return self.state(test_id) in OK

    def last(self, test_id: str) -> dict | None:
        """The newest recorded run of the test (a filler run too: it is a real run): its time, commit and result;
        None without runs."""
        runs = self.by_test.get(test_id) or []
        return runs[-1] if runs else None

    def measure(self, tests: list[Test], limits: dict[str, float]) -> list[Test]:
        """The tests with their speed measured from their runs."""
        for t in tests:
            t.speed = measure(self.by_test.get(t.id, []), limits)
        return tests

    def append(self, results: dict[str, dict], groups: list[tuple[str, str, float, float | None]] = (),
               filler: bool = False) -> None:
        """The run's test results, then its groups' records: (adapter, group, wall, the tests' sum or None when a
        member reported no time). filler: the tests' records say so (see state)."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        at = time.strftime("%Y-%m-%dT%H:%M:%S")
        with self.path.open("a", encoding="utf-8") as f:
            for tid, r in results.items():
                rec = {"test": tid, "commit": self.head, "result": r["result"], "seconds": r.get("seconds"), "at": at}
                if "multiplier" in r:
                    rec.update(load=r["load"], multiplier=r["multiplier"])
                if r.get("moved"):
                    rec.update(moved=r["moved"], speed=r["speed"])
                if filler:
                    rec["filler"] = True
                f.write(json.dumps(rec) + "\n")
            for adapter, group, wall, tests in groups:
                f.write(json.dumps({"adapter": adapter, "group": group, "commit": self.head, "wall": wall,
                                    "tests": tests, "at": at}) + "\n")


def select(tests: list[Test], tags: list[str], nots: list[str], task: bool, ids: list[str] = (),
           new_free: bool = False) -> list[Test]:
    """new_free: an unmeasured test has no speed (as the task's own tests), so no speed selection hides it."""
    files = task_files() if task else None
    unknown = set(ids) - {t.id for t in tests}
    if unknown:
        raise TestsError(f"no such tests: {', '.join(sorted(unknown))} (`run tests list` shows the ids)")
    out = []
    for t in tests:
        eff = t.effective_tags(own=new_free or (files is not None and t.file in files))
        if all(x in eff for x in tags) and not any(x in eff for x in nots) and (files is None or t.file in files) \
                and (not ids or t.id in ids):
            out.append(t)
    return out


def hidden_new(tests: list[Test], chosen: list[Test], tags: list[str], nots: list[str], task: bool,
               ids: list[str]) -> str:
    """The line for unmeasured tests the selection left out only for counting as very-slow; empty when none."""
    picked = {t.id for t in chosen}
    new = [t for t in select(tests, tags, nots, task, ids, new_free=True)  # all: --id may name measured ones
           if t.speed.name is None and t.id not in picked]
    if not new:
        return ""
    return (f"{len(new)} unmeasured test(s) not selected (very-slow until their first run, e.g. {new[0].id}): "
            "`python _echo/echo.py run tests run --unmeasured` measures them")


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
        self.group_seconds: dict[tuple[str, str], float] = {}  # adapter, group: the wall time the adapter reported
        self.lock = threading.Lock()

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
                    data = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}
                    if not isinstance(data, dict):
                        data = {}
                    groups = data.pop("_groups", {})
                    if isinstance(groups, dict):
                        with self.lock:
                            for name, seconds in groups.items():
                                wall = number(seconds)
                                if isinstance(name, str) and wall is not None:
                                    self.group_seconds[(adapter, name)] = wall
                    got = data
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
        """A passed test over its allowed limit x the load's multiplier is too-slow; over the bare one only: under_load.
        Without a load, bare: no-psutil (the adapter reported null: tried, could not) or no-load (reported none)."""
        load = r["load"] if isinstance(r.get("load"), dict) else None
        m = machine_load.multiplier(load, self.cap)
        bare = {} if load else {"bare": "no-psutil" if "load" in r else "no-load"}
        r = {**r, "load": load, "multiplier": m, **bare}
        limit, seconds = t.allowed(self.limits), r.get("seconds")
        if r["result"] == "passed" and isinstance(seconds, (int, float)) and seconds > limit:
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
    """Per adapter: its tests in one call. The exclusive ones are already kept apart by the caller."""
    shared: dict[str, list[Test]] = {}
    for t in tests:
        shared.setdefault(t.adapter, []).append(t)
    return list(shared.items())


def estimate(t: Test, runs: "Runs", limits: dict[str, float]) -> float:
    """The test's last time, else its limit."""
    for rec in reversed(runs.by_test.get(t.id, [])):
        if isinstance(rec.get("seconds"), (int, float)):
            return float(rec["seconds"])
    return t.limit(limits)


def group_units(tests: list[Test]) -> list[list[Test]]:
    """The tests by group, in the order their first test appears: each group one unit, never split."""
    units: dict[tuple[str, str], list[Test]] = {}
    order: list[tuple[str, str]] = []
    for t in tests:
        if t.group_key not in units:
            units[t.group_key] = []
            order.append(t.group_key)
        units[t.group_key].append(t)
    return [units[k] for k in order]


def group_cost(unit: list[Test], cost, wall) -> float:
    """What a group costs: its tests' times, or its last measured wall time when that is longer (a setUpClass the
    tests' own times leave out)."""
    return max(sum(map(cost, unit)), wall(unit[0]))


def split(tests: list[Test], n: int, cost, wall=lambda t: 0.0) -> list[list[Test]]:
    """n parts of about the same time (the most expensive group first, into the part that has the least), in their
    order; whole groups stay in one part. wall: the group's last measured wall time, when one is known."""
    parts: list[list[Test]] = [[] for _ in range(n)]
    load = [0.0] * n
    for unit in sorted(group_units(tests), key=lambda u: group_cost(u, cost, wall), reverse=True):
        i = load.index(min(load))
        parts[i] += unit
        load[i] += group_cost(unit, cost, wall)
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
    """The shared groups split between this folder and borrowed slots, in parallel; then the exclusive ones here,
    a whole group together when a member is exclusive (a group is never split)."""
    exclusive = {t.group_key for t in todo if "exclusive" in t.tags}
    shared = [t for t in todo if t.group_key not in exclusive]
    alone = [t for t in todo if t.group_key in exclusive]
    cost = lambda t: estimate(t, runs, run.limits)  # noqa: E731
    wall = lambda t: runs.wall(t.adapter, t.group_name)  # noqa: E731
    want = int(settings().get("parallel", PARALLEL)) \
        if clean and sum(group_cost(u, cost, wall) for u in group_units(shared)) > PARALLEL_FROM else 0
    extra = borrow(min(want, len(group_units(shared)) - 1))
    results: dict[str, dict] = {}
    try:
        if extra:
            print(f"running in parallel: this folder and {len(extra)} slot(s)", flush=True)

        def part(folder: Path, tests: list[Test]) -> None:
            for adapter, group in batches(tests):
                results.update(run.call(folder, adapter, group))
        threads = [threading.Thread(target=part, args=(f, p))
                   for f, p in zip([ROOT, *extra], split(shared, 1 + len(extra), cost, wall))]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
    finally:
        give_back(extra)
    for unit in group_units(alone):
        results.update(run.call(ROOT, unit[0].adapter, unit))
    return results


def cmd_list(tests: list[Test], runs: Runs, as_json: bool = False, branch: str = "",
             actuality: dict[str, float] | None = None) -> int:
    """With each test its actuality on `branch` (the dev branch by default; no value: 0)."""
    actuality = actuality or {}
    if as_json:
        out = []
        for t in tests:
            last = runs.last(t.id) or {}
            out.append({"id": t.id, "file": t.file, "tags": sorted(t.tags), "group": t.group_name,
                        "speed": t.speed.name, "median": t.speed.median, "measured": t.speed.runs,
                        "state": runs.state(t.id), "runs": len(runs.by_test.get(t.id, [])),
                        "filler_runs": sum(1 for r in runs.by_test.get(t.id, []) if r.get("filler")),
                        "actuality": actuality.get(t.id, 0.0), "last_run": last.get("at"),
                        "last_commit": last.get("commit"), "last_result": last.get("result"),
                        "last_filler": bool(last.get("filler")), "problems": t.lint()})
        print(json.dumps(out))
        return 0
    for t in tests:
        n = len(runs.by_test.get(t.id, []))
        nf = sum(1 for r in runs.by_test.get(t.id, []) if r.get("filler"))
        problems = t.lint()  # once per test: it sorts and joins
        mark = f"  UNCLASSIFIED: {'; '.join(problems)}" if problems else ""
        filler = f" ({nf} filler)" if nf else ""
        last = runs.last(t.id)
        ran = ""
        if last:
            result = last.get("result") or "?"
            if last.get("filler"):
                result += ", filler"
            ran = f"  last {last.get('at') or '?'} ({result}) at {str(last.get('commit') or '?')[:10]}"
        print(f"{t.id}  {t.speed.text()}  [{' '.join(sorted(t.tags))}]  group {t.group_name}  "
              f"{runs.state(t.id)}, {n} run{'s' * (n != 1)}{filler}  actuality {actuality.get(t.id, 0.0):g} on "
              f"{branch}{ran}{mark}")
    print(f"{len(tests)} test{'s' * (len(tests) != 1)}")
    return 0


GroupCost = tuple[str, str, float, float, bool]  # adapter, group, wall, its tests' sum, every member reported time


def group_costs(todo: list[Test], results: dict[str, dict], run: Run) -> list[GroupCost]:
    """The groups this run measured: (adapter, group, wall, the sum of its members' times, every member has one)."""
    groups: dict[tuple[str, str], list[Test]] = {}
    for t in todo:
        if t.id in results:
            groups.setdefault(t.group_key, []).append(t)
    rows = []
    for (adapter, name), tests in groups.items():
        wall = run.group_seconds.get((adapter, name))
        if wall is None or number(wall) is None:
            continue
        times = [number(results[t.id].get("seconds")) for t in tests]
        rows.append((adapter, name, wall, sum(x for x in times if x is not None),
                     all(x is not None for x in times)))
    return rows


def print_group_costs(rows: list[GroupCost]) -> None:
    """Wall time and its tests' sum always; the ratio only when the tests took RATIO_FROM or more and every member
    reported a time (a missing member would make it lie); two adapters with a group of the same name carry theirs."""
    if not rows:
        return
    same = {name for _, name, _, _, _ in rows if sum(1 for r in rows if r[1] == name) > 1}
    print("group costs (wall time, the sum of its tests' times; the run's own parts share its load, so compare "
          "within one quiet run):")
    for adapter, name, wall, spent, complete in sorted(rows, key=lambda r: (r[2], r[0], r[1]), reverse=True):
        label = f"{adapter}:{name}" if name in same else name
        ratio = f", {wall / spent:.1f}x" if complete and spent >= RATIO_FROM else ""
        print(f"group {label}: {wall:.1f}s wall, {spent:.1f}s tests{ratio}")


def settle(tests: list[Test], runs: Runs, limits: dict[str, float], results: dict[str, dict]) -> list[tuple]:
    """Each measured result's speed with this run in the median. A test this run moves to a slower speed passes
    (no red: it moved); (test, speed before, speed after) for each of them."""
    moved = []
    for t in tests:
        r = results.get(t.id)
        if not r or adjusted(r) is None:
            continue
        after = measure([*runs.by_test.get(t.id, []), r], limits)
        r["speed"] = after.name
        if t.speed.name and SPEED.index(after.name) > SPEED.index(t.speed.name):
            r["moved"] = t.speed.name
            if r["result"] == TOO_SLOW:
                r["result"] = "passed"
            moved.append((t, t.speed, after))
        elif t.speed.name is None and r["result"] == "passed":
            print(f"new test {t.id}: {after.text()}")
    return moved


@contextlib.contextmanager
def locked(path: Path, wait: float = 60.0):
    """An OS lock on a file shared by the clone's worktrees and slots (runs in parallel folders): the OS frees it
    when its holder ends, so a killed run leaves nothing to take over."""
    path.parent.mkdir(parents=True, exist_ok=True)
    end = time.monotonic() + wait
    with open(path, "a+b") as f:
        while True:
            try:
                lock_file(f, True)
                break
            except OSError:
                if time.monotonic() > end:
                    raise TestsError(f"{path} is held by another run")
                time.sleep(0.2)
        try:
            yield
        finally:
            lock_file(f, False)


def lock_file(f, on: bool) -> None:
    """Lock (raises OSError when held) or unlock the file's first byte, without waiting."""
    if os.name == "nt":
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK if on else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(f, (fcntl.LOCK_EX | fcntl.LOCK_NB) if on else fcntl.LOCK_UN)


def faster_task(t: Test, before: Speed, after: Speed, commit: str, lock: Path) -> str:
    """A draft task to make the moved test faster: what was done (draft_task)."""
    made = draft_task(FASTER.format(t.id), faster_body(t, before, after, commit), lock)
    return "make it faster (no tasks bundle for a task)" if made is None else made


def draft_task(title: str, body: str, lock: Path) -> str | None:
    """A draft task (bundle tasks, label tests), unless one with its title is not finished yet: what was done; None
    without the tasks bundle. Under `lock`: runs in several slots of one clone see the same thing."""
    if not (HERE / "tasks.py").exists():
        return None
    env = {k: v for k, v in os.environ.items() if k != "ECHO_TASK_SCOPE"}  # echo makes it, outside any agent's chain

    def tasks(*args: str):
        r = subprocess.run([sys.executable, str(ECHO / "echo.py"), "run", "tasks", *args, "--json"], cwd=ROOT,
                           capture_output=True, text=True, encoding="utf-8", env=env)
        if r.returncode != 0:
            raise TestsError(f"tasks {args[0]}: {(r.stderr or r.stdout).strip()}")
        return json.loads(r.stdout)

    try:
        with locked(lock):
            same = [x for x in tasks("list") if x["title"] == title and x["status"] not in ("done", "dropped")]
            if same:
                return f"draft task #{same[0]['id']}: {title} (already open)"
            made = tasks("add", title, "--tier", FASTER_TIER, "--label", "tests", "--body", body)
            return f"draft task #{made['id']}: {title}"
    except (TestsError, ValueError, KeyError) as e:
        return f"no task made: {e}"


def faster_body(t: Test, before: Speed, after: Speed, commit: str) -> str:
    return (f"Test {t.id} ({t.file}) moved from {before.name} to {after.name} at commit {commit}: the median of its "
            f"last {after.runs} load-adjusted times is {after.median:.2f}s, over the {before.name} limit. Make the "
            "test (or the code it runs) faster so that it is back in its speed; never move a test to a slower speed "
            "by hand (speeds are measured, `python _echo/echo.py run tests list` shows them).")


@dataclass
class Fill:
    """`run --fill`: every test (measured), the filler's pool; the seed of its shuffles; the run's --not (and
    ECHO_TESTS_NOT): the filler never runs what the selection may not."""
    tests: list[Test]
    seed: int
    nots: tuple[str, ...] = ()


def report_moved(moved: list[tuple], runs: Runs, changed: list[str]) -> None:
    for t, before, after in moved:
        made = ("; no draft task: this run is not recorded (uncommitted changes), the draft comes with the recorded run"
                if changed else "; " + faster_task(t, before, after, runs.head, runs.path.parent / "faster.lock"))
        if made.startswith("; no task made"):  # the move is recorded: no later run sees it again
            made += (f"; the move is recorded, so add the task yourself: `python _echo/echo.py run tasks add "
                     f"\"{FASTER.format(t.id)}\" --tier {FASTER_TIER} --label tests`")
        print(f"slower: {t.id} moved from {before.name} to {after.text()}{made}")


def keep(runs: Runs, results: dict[str, dict], costs: list[GroupCost], branch: str | None,
         filler: bool = False) -> None:
    """A recorded run: its results but the killed ones, its groups' costs, and the actuality of what finished."""
    runs.append({tid: r for tid, r in results.items() if r["result"] != TIMEOUT},
                [(a, g, w, s if c else None) for a, g, w, s, c in costs], filler)
    actual(runs, branch, [tid for tid, r in results.items() if r["result"] in FINISHED])


def actual(runs: Runs, branch: str | None, ids: list[str]) -> None:
    """These tests finished on the branch: actuality 1 there, said (`list` shows the dev branch by default)."""
    if branch and ids:
        Actuality(runs.path.parent).finished(branch, ids)
        print(f"actuality set on {branch}: {len(ids)} test(s)")


def cmd_run(tests: list[Test], runs: Runs, force: bool, budget: float | None = None, branch: str | None = None,
            fill: Fill | None = None) -> int:
    """branch: whose actuality the recorded run sets (None: none, a detached HEAD)."""
    bad = unclassified(tests)
    if bad:
        raise TestsError("tests without classification; tag them first:\n  " + "\n  ".join(bad))
    if fill and budget is None:
        raise TestsError("--fill fills the time --budget leaves: give it a --budget")
    todo = [t for t in tests if force or not runs.proven(t.id)]
    if len(todo) < len(tests):
        print(f"{len(tests) - len(todo)} test(s) already passed on this code; not run again (--force runs them)")
    changed = dirty(runs.globs)
    cfg = settings()
    run = Run(budget, limits_of(cfg), load_cap(cfg))
    code = selected(todo, runs, run, changed, budget, branch) if todo else 0
    if not changed:  # passed on this very code: as good as a run here
        ran = {t.id for t in todo}
        actual(runs, branch, [t.id for t in tests if t.id not in ran])
    if not branch and not changed and (todo or fill):
        print("actuality not recorded: a detached HEAD has no branch (--branch names one)")
    if fill:
        why = "uncommitted changes (its results would not be recorded)" if changed else \
            "the budget is spent" if run.over.is_set() else "the selected tests did not pass" if code else ""
        if why:
            print(f"filler skipped: {why}")
        else:
            filler(fill, tests, runs, run, branch)
    return code


def selected(todo: list[Test], runs: Runs, run: Run, changed: list[str], budget: float | None,
             branch: str | None) -> int:
    """The selected tests' pass: its exit code."""
    results = execute(todo, runs, run, clean=not changed)
    costs = group_costs(todo, results, run)
    moved = settle(todo, runs, run.limits, results)
    bad = {tid: r for tid, r in results.items() if r["result"] not in OK}
    for tid, r in results.items():
        if r.get("under_load") and not r.get("moved"):
            print(f"passed only under load: {tid}{why_slow(r)}")
    report_moved(moved, runs, changed)
    for tid, r in bad.items():
        print(f"{r['result']}: {tid}{why_slow(r) if r['result'] == TOO_SLOW else ''}")
    if any(r["result"] == TOO_SLOW for r in bad.values()):
        print("too-slow: over the limit of the speed after the test's measured one. One run over it can be noise (the "
              "speed did not move): run it again. When it stays over, make the test (or the code it runs) faster; "
              "its speed is measured from its runs, never set by a tag")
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
        keep(runs, results, costs, branch)
    print_group_costs(costs)
    return 3 if run.over.is_set() else 1 if bad else 0


def filler(fill: Fill, chosen: list[Test], runs: Runs, run: Run, branch: str | None) -> None:
    """The time the run has left (a clean tree, the selected pass green), filled: tests by lowest actuality on the
    dev branch (pick_filler), very-slow, unmeasured and --not ones never, in a shuffled order. Its outcomes never
    change the exit code, and its records prove nothing and fail nothing (Runs.state): lines starting `filler ` name
    what failed, depends on the order (failed in the shuffle, passed alone right after) or was too-slow, with the
    commit, and a failure gets a draft task. A test the window killed is not recorded."""
    taken = {t.id for t in chosen}
    pool = [t for t in fill.tests if t.id not in taken and t.speed.name not in (None, SPEED[-1])
            and not t.problems() and not set(fill.nots) & t.effective_tags()]
    dev = branch_name(dev_branch())
    rng = random.Random(fill.seed)
    cost = lambda t: estimate(t, runs, run.limits)  # noqa: E731
    left = run.left() or 0.0
    picks = pick_filler(pool, Actuality(runs.path.parent).of(dev), cost, left, rng,
                        usable=lambda t: not runs.proven(t.id))
    if not picks:
        print(f"filler at {runs.head}: no test to pick (every one is selected, passed on this code, very-slow, "
              "unmeasured or excluded by --not)")
        return
    planned = sum(map(cost, picks))
    window = left if planned <= left else max(left, sum(t.allowed(run.limits) for t in picks))
    grown = f", grown from {left:.1f}s for {len(picks)} test(s)" if window > left else ""
    print(f"filler at {runs.head}: {len(picks)} test(s), lowest actuality on {dev} first, shuffled (seed "
          f"{fill.seed}), window {window:.1f}s{grown}; its outcomes never change the exit code", flush=True)
    frun = Run(window, run.limits, run.cap)
    order = shuffled(picks, rng)
    results = execute(order, runs, frun, clean=True)
    costs = group_costs(order, results, frun)
    report_moved(settle(order, runs, frun.limits, results), runs, [])
    for t in order:
        r = results[t.id]
        if r["result"] == "failed" and not frun.over.is_set():
            alone = frun.call(ROOT, t.adapter, [t])[t.id]  # not recorded: the shuffled run's result stands
            r["alone"] = alone["result"]
            if alone["result"] in OK:
                r["order"] = True
    lines = []
    lock = runs.path.parent / "faster.lock"
    for t in order:
        r = results[t.id]
        if r.get("order"):
            lines.append(f"filler order-dependent: {t.id} at {runs.head}" + drafted(draft_task(
                LEAKS.format(t.id), leaks_body(t, runs.head, [x for x in order if x.adapter == t.adapter]), lock),
                LEAKS.format(t.id)))
        elif r["result"] in ("failed", "missing"):
            lines.append(f"filler {r['result']}: {t.id} at {runs.head}" + drafted(draft_task(
                FIX.format(t.id), fix_body(t, runs.head, r["result"], fill.seed, r.get("alone")), lock),
                FIX.format(t.id)))
        elif r["result"] == TOO_SLOW:
            lines.append(f"filler too-slow: {t.id} at {runs.head}{why_slow(r)}")
        elif r["result"] == TIMEOUT:
            lines.append(f"filler killed by the window, not recorded: {t.id}")
    ok = sum(1 for r in results.values() if r["result"] in OK)
    print("\n".join(lines + [f"filler: {ok} passed or skipped, {len(results) - ok} not"]))
    keep(runs, results, costs, branch, filler=True)
    print_group_costs(costs)


def drafted(made: str | None, title: str) -> str:
    """`; draft task #N: TITLE[ (already open)]` after a filler line; without a task `; no draft task (WHY): ...`,
    how to add it by hand."""
    if made is None or made.startswith("no task made"):
        why = made[len("no task made: "):] if made else "no tasks bundle"
        return (f"; no draft task ({why}): add it by hand, `python _echo/echo.py run tasks add \"{title}\" "
                f"--tier {FASTER_TIER} --label tests`")
    return f"; {made}"


def fix_body(t: Test, commit: str, result: str, seed: int, alone: str | None) -> str:
    """`alone`: the result of the rerun alone right after (failed only); None: there was none."""
    how = ("the adapter did not report it" if result == "missing" else
           f"run again alone right after, it {alone} too" if alone else
           "not run again alone: the window was over")
    return (f"Test {t.id} ({t.file}) {result} at commit {commit}, run by the filler (tests picked into a run's time "
            f"left; shuffled with seed {seed}); {how}. Repeat it with `python _echo/echo.py run tests run --id "
            f"{t.id} --force`. Find out whether the code or the test is wrong and fix that cause; never loosen or "
            "skip the test.")


def leaks_body(t: Test, commit: str, order: list[Test]) -> str:
    """`order`: the filler's tests of t's adapter, in the shuffled order they ran in."""
    ids = " ".join(x.local_id for x in order[:order.index(t) + 1])
    return (f"Test {t.id} ({t.file}) failed at commit {commit} in the filler's shuffled order and passed run alone "
            "right after: its result depends on the order. It leaks state to the tests after it, or needs state a "
            f"test before it left. The order of adapter {t.adapter} up to it: {ids}. Repeat it with those ids, one "
            f"per line in that order, in a file IDS: `python _echo/scripts/test-adapters/{t.adapter}.py run IDS "
            "REPORT` (`run --fill --seed N` picks other tests now: the filler set the actuality of these to 1). "
            "Make it (and the tests it meets) clean up after themselves and set up what they need.")


def cmd_merged(branch: str, into: str, conflicts: bool) -> int:
    """`into` takes the highest actuality of each test; a merge into the dev branch then decays the tests not run in
    `branch`."""
    branch, into, dev = branch_name(branch), branch_name(into), branch_name(dev_branch())
    if branch == into:
        raise TestsError(f"{branch} merged into itself")
    decay = (DECAY_CONFLICTS if conflicts else DECAY) if into == dev else None
    tip = next((c for c in (git("rev-parse", "--verify", "-q", f"{ref}^{{commit}}", check=False)
                            for ref in (branch, f"origin/{branch}")) if c), None)
    lost = Actuality(journal()).merged(branch, into, decay, from_dev=branch == dev, tip=tip)
    if lost is None:
        print(f"{branch}{f' at {tip[:10]}' if tip else ''} was already merged into {into}: nothing changes")
        return 0
    what = f"; {lost} test(s) not run in {branch} lost {decay:g}" if decay else \
        " (not the dev branch: nothing decays)"
    print(f"{into} took the highest actuality of each test from {branch}{what}")
    return 0


def limits_of(cfg: dict) -> dict[str, float]:
    return {**LIMITS, **(cfg.get("limits") or {})}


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
    moved = moved_here(tests, runs)
    if moved:  # no red (the decision): shown so the PR's reviewer sees it
        print("\n".join(["tests that became slower on this branch (a draft task makes each faster):"] + moved))
    if errors:
        print("\n".join(errors))
        return 1
    return 0


def cmd_lint(tests: list[Test], staged: bool) -> int:
    if staged:
        files = set(lines_of(git("diff", "--cached", "--name-only")))
        tests = [t for t in tests if t.file in files]
    errors = [f"{t.id} ({t.file}): {'; '.join(wrong)}" for t in tests if (wrong := t.lint())]
    if errors:
        print("tests with wrong tags (no speed tag: speed is measured; load: at most one cpu|gpu|disk-low|mid|high):"
              "\n  " + "\n  ".join(errors))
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
        if name == "list":
            s.add_argument("--json", action="store_true")
        if name in ("list", "run"):
            s.add_argument("--branch")
        s.add_argument("--unmeasured", action="store_true")
        if name == "run":
            s.add_argument("--force", action="store_true")
            s.add_argument("--budget", type=float)
            s.add_argument("--fill", action="store_true")
            s.add_argument("--seed", type=int)
    s = sub.add_parser("merged")
    s.add_argument("branch")
    s.add_argument("--into", required=True)
    s.add_argument("--conflicts", action="store_true")
    s = sub.add_parser("lint"); s.add_argument("--staged", action="store_true")
    sub.add_parser("deps")
    args = p.parse_args(argv)
    if args.cmd == "deps":
        return cmd_deps()
    try:
        if args.cmd == "merged":
            return cmd_merged(args.branch, args.into, args.conflicts)
        tests = discover()
        if args.cmd == "lint":
            return cmd_lint(tests, args.staged)
        if not adapters():
            print(f"no test adapters in {ADAPTERS.relative_to(ROOT).as_posix()}/; install one (e.g. bundle "
                  "tests-dotnet) or write your own")
        nots = args.nots + [t for t in os.environ.get("ECHO_TESTS_NOT", "").split(",") if t.strip()]
        runs = Runs(ignore_globs())
        tests = everything = runs.measure(tests, limits_of(settings()))
        if args.unmeasured:  # each once, with the very-slow limit, whatever a speed selection says
            tests = [t for t in tests if t.speed.name is None]
        chosen = select(tests, args.tag, nots, args.task, args.ids, new_free=args.unmeasured)
        hidden = "" if args.unmeasured else hidden_new(tests, chosen, args.tag, nots, args.task, args.ids)
        if hidden:  # never silent: a fresh clone would otherwise select nothing and pass
            print(hidden, file=sys.stderr if args.cmd == "list" else sys.stdout)
        tests = chosen
        if args.cmd == "list":
            branch = branch_name(args.branch or dev_branch())
            return cmd_list(tests, runs, args.json, branch, Actuality(runs.path.parent).of(branch))
        if args.cmd == "run":
            fill = Fill(everything, random.randrange(10 ** 6) if args.seed is None else args.seed, tuple(nots)) \
                if args.fill else None
            branch = branch_name(args.branch) if args.branch else current_branch()
            return cmd_run(tests, runs, args.force, args.budget, branch, fill)
        return cmd_check(tests, runs, argv[1:])
    except TestsError as e:
        print(f"tests: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
