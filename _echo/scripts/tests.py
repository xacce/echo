"""Tests: tags, runs, and proof that the code at HEAD passed them. Run through `python _echo/echo.py run tests ...`.

  list  [SELECT] [--json] [--branch B]
                            tests, their measured speed and its median, groups, tags, state on HEAD, number of runs
                            and actuality on branch B (default: the dev branch); --json also each test's group
                            (NAME:GROUP, the test's own id when it has none) and its size, and its last run (result,
                            commit, time) in the journal: any commit, any branch of the clone
  groups [SELECT] [--all]   the cost of the selected tests' groups in their last runs (the costliest, --all: every one)
  run   [SELECT] [--force] [--budget SECONDS] [--fill]
                            run the selected tests not yet passed on HEAD; exclusive ones alone, one by one, last.
                            --budget: the whole run's clean seconds (below); spent, the run is killed (exit
                            code 3).
                            --fill (needs --budget): the time the budget has left after them goes to the filler
  status                    the journal's verdict at the dev and staging heads for `echo status` (JSON): green
                            when every test the last discovery listed passed on that code, red when some failed,
                            stale when a test has no run at it; holds the release when the dev branch has work to
                            move into staging and its tests are red (failed or over the limit); stale stays in
                            the card and holds nothing
  merged BRANCH --into B [--conflicts] [--no-decay]
                            BRANCH was merged into B: B takes each test's higher actuality; into the dev branch,
                            then every test that did not run on BRANCH loses 0.1 (0.2 with --conflicts; --no-decay:
                            none, for runs on a side branch that merged nothing, e.g. a tests refresh)
  check [SELECT]            every selected test is classified and passed on HEAD
  lint  [--staged]          every test is classified and has no speed tag (only tests in staged files with --staged)
  deps                      install psutil for the load below (pip, user site), run on echo:bundles-changed;
                            when pip fails, a record in `problems` and limits work unscaled
  adapter check NAME        the adapter answers its contract: `list` prints valid JSON, every test an id and a
                            file, the ids unique; `run` of one test writes its report; says what is wrong. Each
                            call is bounded (list 15s, the test the very-slow limit plus a minute) and its whole
                            tree killed at the bound
  owners [--task N] [--chain C] [--area A] [--json]
                            each test's owner from the catalog (nothing is listed or run): the task that added it,
                            its chain and areas, or `base` (it was there before the catalog); the filters together
  owners base               every listed test in no catalog file goes into base.json (once, on the dev branch, when
                            the catalog ships; again only for tests that came in without an owner)
  owners record --task N [--chain C] [--area A ...]
                            the tests listed now that are in no catalog file and in a file the branch changed
                            since its base (ECHO_PR_BASE, else the dev branch) are the task's: added to its file,
                            committed on the current branch (only that file); other ids in no file stay unowned and
                            are named; run by the workflow at hand-in. Ids in the task's file no longer listed (the
                            task deleted them) leave it; the task's tests, and those it deleted, leave perma red (the
                            branch carries that into the dev branch only with its merge)
  owners bind --task N [--chain C] --id ID ...
                            these listed tests are the task's from its start: into its file, committed on the current
                            branch (only that file); --task selects them, whatever their speed (a chain that fixes them)
  perma [--json]            the perma red tests: each with its file (none: no longer listed), since and why
  perma add ID ... --why TEXT
                            mark them perma red (_echo/tests/perma_red.json, tracked in git; not committed)
  perma clear ID ...        take the mark off (not committed)

SELECT: --tag T (the test has every one), --not T (has none of them), --task (the task's tests by the owner catalog
below: its chain's and its new ones not recorded yet; a test it only edited that another task or base.json owns is
not the task's; without base.json it says so on stderr), --id ID (only these tests, NAME:ID as `list` prints them),
ECHO_TESTS_NOT=T,T adds `--not` for each (a
pipeline that never runs some speed, e.g. very-slow, sets it for the PR check; it holds for --id too). A speed selects by the measured speed below. --unmeasured: only the tests without a measured
run, each with the very-slow limit (a fresh clone measures them once); a selection that leaves unmeasured tests out
(they count as very-slow) says how many.

Tags are the test framework's categories. Speed is measured, never tagged: fast, medium, slow, very-slow, each a
limit on one test's time: fast 1.5s, medium 5s, slow 15s, very-slow 150s ("tests": {"limits": {...}} in
_echo/config.json changes them). A test's speed is the first whose limit holds the median of its last 5
load-adjusted times (seconds / the load's multiplier, 1 for runs without one, of runs that passed or were too-slow)
in runs.jsonl; of an even count the lower middle one, so one outlier never moves a test. A test without such a run
is new: it runs with the very-slow limit and that run gives its speed; until then it selects as very-slow, but as
one of the task's own tests (--task) or with --unmeasured it has no speed, so `--not very-slow` runs it only there.
A perma red test (`perma`: it failed outside the responsibility of whoever ran it) is never selected, nor picked by
the filler: only as one of the task's own tests (--task, the task that fixes it) or named with --id.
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
low|mid|high; none means low. perf: the test proves performance. exclusive: the test runs alone. staging: the test
must pass before the dev branch goes into the staging branch (matt-flow's release task runs it whatever its speed,
very-slow too). Other categories are allowed and ignored.

A test passed on HEAD when its latest run on a commit that differs from HEAD only in ignored files passed (or was
skipped by the framework). Ignored files: `_echo/tests-ignore.txt`, one glob per line (`*` also matches `/`);
without the file: *.md and _echo/*. Runs on a working tree with other uncommitted changes are not recorded.
Runs are kept in <git-common-dir>/echo-tests/runs.jsonl: local to the clone, shared by its worktrees; each with
its seconds, the load ({"cpu": u, "disk": u}) and the limit's multiplier.

Parallel: on a clean working tree, a run that would take over 30s (by the tests' last times, else their limits)
borrows free prepared slots (bundle slots, `slots reserve --detach`) at the same commit, splits the tests between
them and this folder and gives the slots back after. "tests": {"parallel": N} caps the slots (default 4, 0: off).
A killed run (budget) kills the adapters' whole process trees.

Budget: in clean seconds, never for the time the machine's load took. While the run goes its process samples the
load by others (scripts/machine_load.py Budget: every second, CPU of everything but the run's own process tree,
ended processes included; not disk, which has no per-process split) and each wall second spends
1 / min(cap, 1 / (1 - u)) of the budget, the multiplier the limits use: an idle machine spends it at wall speed, a
loaded one up to cap times slower. The run is killed only when the clean seconds are spent. Without psutil clean
seconds are wall seconds. A run with a budget ends with its verdict, one line: `budget: Cs clean of Bs spent in Ws
wall; load by others: cpu (mean and peak), the multiplier`; with --fill it comes after the filler and counts its
window too, and the time between (the report, the filler's pick) spends the run's budget before the filler takes
what is left; a window grown for the filler's minimum shows in it: `of Bs + Gs for the filler`.

Groups: tests that share their preparation (a unittest class, a .NET fixture) are one group. A parallel run gives
whole groups to the parts, never part of one (exclusive tests are the exception: each runs alone). A test without a
group is its own. After a run the costliest groups that reported their wall time are printed with their cost: the wall
time against the sum of their tests' times; a group that also reports its setup (what its fixtures take once for all
its tests) is judged by that, else by the difference. Only a group whose tests all passed has a cost. `groups` shows
the last numbers, one per group, kept in <git-common-dir>/echo-tests/groups.json next to the runs; a rerun of fewer
tests than the group has updates only the setup.

Actuality: a number 0..1 per test and branch, kept in <git-common-dir>/echo-tests/actuality.json next to the runs. A
recorded run that finished a test (passed, failed or too-slow) sets it to 1 on the current branch; a test killed by
the budget, skipped or missing, a run that is not recorded (uncommitted changes) and a detached HEAD (no branch)
change nothing. A test the file does not hold is at 0. Like the runs it is local to the clone: another clone, a
colleague's or CI's, has its own. `merged BRANCH --into B` (called by whoever merged: a squash merge leaves no ancestry
to read): each test that ran on BRANCH since its last merge is at the higher of the two on B; when B is the dev branch
every other test then loses 0.1, 0.2 with --conflicts, floor 0 (--no-decay: nothing is lost, for BRANCH that
merged no code, such as a refresh run on its own branch). Merges into other branches never decay; they hand
BRANCH's runs on to B (a task's runs count for its chain), but a merge out of the dev or staging branch (bringing a
branch up to date) hands none on. Then BRANCH's record is dropped: its runs are handed in, its next merge counts only
new ones, and a branch name used again starts at 0 (the dev and staging branches keep theirs). A BRANCH that is no
branch (local or origin's) and has nothing kept is refused, as is a B that is no branch.

A run's bad tests: one line each, `RESULT: ID` (failed, too-slow, timeout, missing) at the line's start; no other
line starts with one of those words and a colon (`note: ...` explains too-slow), so scripts read them by that shape.

Filler (run --fill): after the selected tests the time the budget has left is filled with other tests, never fewer
than 3 (the window grows for them: with --fill the budget bounds the selected tests, the whole run may take
longer). Pick: the test with the lowest actuality on the dev branch (ties in random order), then other tests of its
group, lowest actuality first, up to 50% of the time left; then the next lowest test outside that group, and so on
while the time lasts; when fewer than 3 fit, the next picks are taken anyway (the group's passed-over tests only
when nothing else is left). A test's time: its last, else its speed's limit (its group's preparation counted on the
first one). Never very-slow or unmeasured tests. The picks run in a shuffled order, in parallel when long, and are
recorded like any run (one killed when the window ends is not recorded and keeps its actuality). A failed or
too-slow one runs again alone, in the window, and that result is the one recorded (with "shuffled": what it gave
first): too-slow again is too-slow, failed again is failed. Failed and then passed alone is order-dependent (the
record keeps "order_dependent") when the adapter kept the shuffled order, else flaky ("flaky"). A too-slow the
window left no time to run alone is not recorded (actuality kept), like a killed one; a failure stays a failure.
Filler outcomes never change the exit code; the section that starts with the line `filler at COMMIT: ...` lists
them, one per line: `  failed: ID`, `  order-dependent: ID`, `  flaky: ID`, `  too-slow: ID`. No filler on a run
with uncommitted changes (nothing would be recorded) or after the selected tests went over the budget.

Adapters run the tests of one language or runner. Echo's own live in `_echo/scripts/test-adapters/NAME.py` and only a
bundle may put a file there (one it did not deliver is refused by name, so a project's adapter is moved out, not
copied; without that record, echo cannot tell); a project's own live in `echo-adapters/NAME.py` (`tests.adapters` in
_echo/config.json: another folder, never inside _echo, which is refused; install and upgrade never touch it), and a
`_`-prefixed file or `__init__.py` is a helper, not an adapter, in either folder. A name belongs to echo: a name in
both folders is an error naming both files, and avoiding it means another name, whose test ids (NAME:ID) differ, so
the journal, the actuality and the proof start over (an own `pytest` beside the installed `python` runs every test
twice). From the repo root:
  NAME.py list              stdout: JSON [{"id": ID, "file": REPO_PATH, "tags": [TAG, ...], "group": G}, ...]
                            id: unique in the adapter; file: the test's file from the repo root, forward slashes
                            ("tests/test_x.py"); group: optional, a name of the group inside the adapter
  NAME.py run IDS REPORT    IDS: a file, one ID per line, in the order to run them (as far as the framework can
                            order tests: the filler's order is shuffled). Writes REPORT: JSON {ID: {"result":
                            "passed" | "failed" | "skipped", "seconds": N}}. A test missing from the report did not
                            run (an error). "$ordered": true when the tests ran in the order of the ids (without
                            it a test of the filler that passes alone is flaky, not order-dependent).
                            The key "$groups" is optional: {GROUP: {"seconds": N, "setup": N}}, for each group the
                            call ran: its wall time in this call, and setup: what its fixtures took (optional). A
                            group run in several calls (an exclusive test is a call of its own) is summed.
                            Optional per test: "load": machine_load.between() over the test itself, in its
                            process; null: the adapter could not measure it (psutil missing). Without a load
                            the test's limit is not scaled.
An adapter with no test yet is fine (`list` prints `[]`). `adapter check NAME` bounds both calls: list 15s, the one
test the very-slow limit plus a minute; the whole process tree is killed at the bound (an adapter that starts a build
holds the pipes, so the kill comes first and the reading after) and the timeout is the problem it names.
Test ids are NAME:ID.

Owners: a catalog tracked in git, _echo/tests/owners/: a file per task, TASK.json {"task": N, "chain": C, "areas":
[A, ...], "tests": [ID, ...]}, so tasks in parallel never write the same file, and base.json {"tests": [ID, ...]}:
the tests that were there before the catalog, with no owner. At hand-in the workflow (matt-flow) runs `owners
record`: the tests the adapters list on the task's branch that are in no catalog file and in a file the branch
changed since its base (ECHO_PR_BASE, else the dev branch) are new and go into the task's file, which echo commits
there; it travels with the branch into dev like any change. Any other id in no catalog file (a record that failed, a branch
from before the catalog) is not this task's: it stays unowned, named in the output (`owners: unowned ...`), until
`owners base` takes it. A renamed test is a new id. Nothing is read from test code: an adapter only lists an id and
its file. Without base.json `record` refuses (every test would be new): `owners base` on the dev branch first.
--task: the tests of each catalog file (not base.json) that changed between the branch's fork from the dev branch and
HEAD (its chain's tasks: on a task's branch off its chain's branch, its own file and those merged into the chain's
branch before it), plus the new tests `record` would take now. Areas are recorded only; no selection reads them.
Without base.json every test is unrecorded, so only that new-test rule decides: --task is then the tests in the files
the branch changed, the old rule, and says so on stderr each time; `owners base` on the dev branch starts the catalog.
"""
import argparse
import contextlib
import fnmatch
import hashlib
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
ADAPTERS = HERE / "test-adapters"  # echo's own, only what a bundle delivered; a project's live outside _echo
PROJECT_ADAPTERS = "echo-adapters"  # the project's own folder: `tests.adapters` in _echo/config.json
LIST_TIMEOUT = 15.0  # `adapter check`: seconds its `list` gets; the one test gets the very-slow limit plus a minute
OWNERS = ECHO / "tests" / "owners"  # the owner catalog, tracked in git: TASK.json per task and base.json
BASE = "base"  # owners/base.json: the tests there before the catalog, no owner
PERMA = "perma_red.json"  # next to owners/: {ID: {"since": COMMIT, "why": TEXT}}, tracked in git
UNOWNED = "owners: unowned "  # the line of `owners record` naming listed ids in no catalog file that are not the task's
NO_CATALOG = ("no owner catalog ({}): --task takes the tests in the files the branch changed, the old rule; "
              "`python _echo/echo.py run tests owners base` on the dev branch starts it")  # stderr, each --task

import machine_load  # noqa: E402

SPEED = ("fast", "medium", "slow", "very-slow")
RECENT = 5  # a test's speed: the median of its last RECENT load-adjusted times
MEASURED = ("passed", "too-slow")  # results whose seconds measure the test
LIMITS = {"fast": 1.5, "medium": 5.0, "slow": 15.0, "very-slow": 150.0}
PARALLEL = 4
PARALLEL_FROM = 30.0  # seconds a run would take before it borrows slots
TOO_SLOW, TIMEOUT = "too-slow", "timeout"
HEADROOM = 4  # a run is too-slow over the next speed's limit, at most this times its own
LOADS = ("cpu", "gpu", "disk")
LEVELS = ("low", "mid", "high")
DEFAULT_IGNORE = ("*.md", "_echo/*")
OK = ("passed", "skipped")
GROUPS_KEY = "$groups"  # in an adapter's report: the groups' times
ORDERED_KEY = "$ordered"  # in an adapter's report: true when the tests ran in the order of the ids
GROUP_SHOWN, GROUPS_SHOWN = 1.0, 10  # a run prints the costliest groups, those with this many seconds of preparation
PIP_FAILED = "tests: pip could not install psutil"
NO_PSUTIL = "tests: psutil is missing"
DEPS = "python _echo/echo.py run tests deps"
FASTER = "make test {} faster"
FINISHED = ("passed", "failed", TOO_SLOW)  # a run that finished a test: its actuality on the branch is 1
DECAY, DECAY_CONFLICTS = 0.1, 0.2  # what a merge into the dev branch takes from each test that did not run
FILL_MIN, FILL_GROUP = 3, 0.5  # the filler: at least this many tests; a pick's group mates, this share of the time left
FILLER = "filler at "  # the first line of the filler's section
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
    group: str = ""
    group_size: int = 1  # the tests the adapter lists in this test's group, selected or not
    path: str = ""  # the adapter's file from the repo root (echo's folder or the project's)

    def __post_init__(self):
        self.speed_tags = frozenset(t for t in self.tags if t in SPEED)
        self.tags = self.tags - self.speed_tags
        self.speed = self.speed or Speed()
        self.path = self.path or f"{rel(ADAPTERS)}/{self.adapter}.py"

    @property
    def local_id(self) -> str:
        return self.id.split(":", 1)[1]

    @property
    def group_id(self) -> str:
        """NAME:GROUP; a test without a group is its own."""
        return f"{self.adapter}:{self.group}" if self.group else self.id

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


SETTINGS: dict | None = None  # `tests` of _echo/config.json, read once per process: several places ask for it


def settings() -> dict:
    """"tests" in _echo/config.json (the main checkout's: slots may not have it)."""
    global SETTINGS
    if SETTINGS is not None:
        return SETTINGS
    SETTINGS = {}
    for base in (main_root(), ROOT):
        p = base / "_echo" / "config.json"
        if p.exists():
            try:
                SETTINGS = json.loads(p.read_text(encoding="utf-8-sig")).get("tests") or {}
            except ValueError:
                SETTINGS = {}
            break
    return SETTINGS


def rel(p: Path) -> str:
    """`p` from the repo root when it is inside it, else as it is."""
    try:
        return p.relative_to(ROOT).as_posix()
    except ValueError:
        return p.as_posix()


def project_adapters() -> Path:
    """The project's own adapter folder: `tests.adapters` in _echo/config.json, default echo-adapters. It must lie
    outside _echo: that folder is a bundle's, so a file there is refused as echo's and a setting pointing into it
    leaves no way out."""
    name = settings().get("adapters", PROJECT_ADAPTERS)
    if not isinstance(name, str) or not name.strip():
        raise TestsError(f"tests.adapters in _echo/config.json must be a folder path, not {name!r}")
    given = Path(name.strip())
    p = (given if given.is_absolute() else ROOT / given).resolve()
    echo = ECHO.resolve()
    if p == echo or echo in p.parents:
        raise TestsError(f"tests.adapters in _echo/config.json points into _echo ({rel(p)}); a project's adapters "
                         f"live outside it, e.g. {PROJECT_ADAPTERS}/")
    return p


def adapter_dirs() -> list[Path]:
    """Echo's own adapters, then the project's; a missing folder has none."""
    return [ADAPTERS, project_adapters()]


def delivered() -> set[str]:
    """The files echo's bundles put in _echo (`file:` items of _echo/bundles.json), e.g. scripts/tests.py.
    Empty when the record is missing or torn: an old install is then not told what is not echo's."""
    try:
        record = json.loads((ECHO / "bundles.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return set()
    return {str(i).removeprefix("file:") for b in record.values() if isinstance(b, dict)
            for i in (b.get("items") or {})}


def echo_adapters() -> list[Path]:
    """Echo's own adapters (`_`-prefixed files are helpers, as in the project's folder): a file no bundle delivered
    is a project's, written by hand where echo writes, and is refused by name (a name in both folders would stop
    every tests command, the pre-commit lint too)."""
    found = sorted(p for p in ADAPTERS.glob("*.py") if not p.name.startswith("_")) if ADAPTERS.exists() else []
    known = delivered()
    for p in found:
        if known and f"scripts/test-adapters/{p.name}" not in known:
            raise TestsError(f"adapter {p.stem}: {rel(p)} is not echo's (no bundle wrote it); move it to "
                             f"{rel(project_adapters())}/{p.name} - nothing removes the old copy for you")
    return found


def adapters() -> list[Path]:
    """One file per adapter name: echo's own, then the project's (`*_`-prefixed and `__init__.py` are helpers, not
    adapters). A name in both is an error naming both files."""
    found: dict[str, Path] = {}
    for p in echo_adapters():
        found[p.stem] = p
    base = project_adapters()
    for p in sorted(base.glob("*.py")) if base.exists() else []:
        if p.name.startswith("_"):
            continue
        if p.stem in found:
            raise TestsError(f"adapter {p.stem}: {rel(found[p.stem])} and {rel(p)}: one name, one adapter; a name "
                             "belongs to echo, so pick another one (its ids change with it)")
        found[p.stem] = p
    return [found[k] for k in sorted(found)]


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
                           group=str(t.get("group") or ""), path=rel(a)) for t in items]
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


def fork_point() -> str:
    """Where the current branch left the dev branch (ECHO_PR_BASE: another base); empty when unknown."""
    import pr
    b = os.environ.get("ECHO_PR_BASE") or pr.base(ROOT, fetch=False)
    return git("merge-base", b, "HEAD", check=False)


def task_files() -> set[str]:
    mb = fork_point()
    return set(lines_of(git("diff", "--name-only", mb, "HEAD"))) if mb else set()


def chain_records() -> set[str]:
    """The catalog files (their stems, not base.json) the branch brought since it left the dev branch: its chain's
    tasks', on a task's branch also those merged into the chain's branch before it started. Against the dev branch,
    never ECHO_PR_BASE (fork_point): a task's base is its chain's branch, which already holds task 1's file, so that
    diff would drop task 1's tests from task 2."""
    import pr
    try:
        dev = pr.base(ROOT, fetch=False)
    except pr.PrError as e:
        dev = os.environ.get("ECHO_PR_BASE")  # no dev branch to read: the base it was given
        if not dev:
            raise TestsError(f"--task: {e}")
    mb = git("merge-base", dev, "HEAD", check=False)
    if not mb:
        return set()
    changed = lines_of(git("diff", "--name-only", mb, "HEAD", "--", rel(OWNERS)))
    return {Path(f).stem for f in changed if f.endswith(".json")} - {BASE}


def unrecorded(tests: list[Test], cat: dict[str, dict]) -> tuple[set[str], list[str]]:
    """The listed ids in no catalog file: (those in a file the branch changed, its new tests; the others)."""
    have, files = owned(cat), task_files()
    unowned = {t.id: t.file for t in tests if t.id not in have}
    new = {i for i, f in unowned.items() if f in files}
    return new, sorted(set(unowned) - new)


def task_tests(tests: list[Test]) -> set[str]:
    """--task: the tests of the chain's catalog files and the branch's new tests not recorded yet."""
    cat = catalog()
    return {t for name in chain_records() & set(cat) for t in cat[name]["tests"]} | unrecorded(tests, cat)[0]


def moved_here(tests: list[Test], runs: "Runs") -> list[str]:
    """The tests that moved to a slower speed in runs of this branch's commits (since it left the dev branch)."""
    mb = fork_point()
    if not mb:
        return []
    mine = set(lines_of(git("rev-list", f"{mb}..HEAD", check=False)))
    return [f"  {t.id}: {rec['moved']} -> {rec['speed']} at {rec['commit'][:10]}" for t in tests
            for rec in runs.by_test.get(t.id, []) if rec.get("moved") and rec["commit"] in mine]


def journal_record(line: str) -> dict | None:
    """A test's run from a line of runs.jsonl; None for anything else: the journal is shared by every worktree and
    slot of the clone, whose tests bundles may be other versions writing other records (or a torn last line)."""
    try:
        rec = json.loads(line)
    except ValueError:
        return None
    ok = isinstance(rec, dict) and all(isinstance(rec.get(k), str) for k in ("test", "commit", "result"))
    return rec if ok else None


def same_code(commit: str, head: str, globs: list[str], cache: dict[tuple[str, str], bool]) -> bool:
    """`commit` differs from `head` only in ignored files (so a run there proves the code at `head` too)."""
    key = (commit, head)
    if key not in cache:
        r = subprocess.run(["git", "diff", "--name-only", commit, head], cwd=ROOT, capture_output=True,
                           text=True, encoding="utf-8")
        cache[key] = r.returncode == 0 and all(ignored(f, globs) for f in lines_of(r.stdout))
    return cache[key]


def tree_code(commit: str, globs: list[str]) -> str:
    """The commit's tree without the ignored files: a run there proves any head with the same hash, and status
    compares strings instead of running a diff per journal line."""
    tree = git("ls-tree", "-r", "--full-tree", commit)
    keep = sorted(line for line in tree.splitlines() if line and not ignored(line.split("\t", 1)[1], globs))
    return hashlib.sha256("\n".join(keep).encode("utf-8")).hexdigest()


class CodeCache:
    """commit -> tree hash, kept in codes.json next to the runs: a journal line without `code` costs one hash per
    new commit, not one per status call (the journal is never pruned)."""

    def __init__(self, folder: Path, globs: list[str]):
        self.path = folder / "codes.json"
        self.globs = globs
        try:
            got = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            got = {}
        self.codes = ({k: v for k, v in got.items() if isinstance(k, str) and isinstance(v, str)}
                      if isinstance(got, dict) else {})
        self.changed = False

    def of(self, commit: str) -> str:
        if commit not in self.codes:
            try:
                self.codes[commit] = tree_code(commit, self.globs)
            except TestsError:  # a line another bundle version wrote with no commit here: it proves nothing
                self.codes[commit] = ""
            self.changed = True
        return self.codes[commit]

    def save(self) -> None:
        if self.changed:
            try:
                replace_json(self.path, self.codes)
            except OSError:  # a read-only clone keeps hashing old commits
                pass


class Runs:
    """The run journal and what it proves about HEAD."""

    def __init__(self, globs: list[str]):
        common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir"))
        self.path = common / "echo-tests" / "runs.jsonl"
        self.globs = globs
        self.head = git("rev-parse", "HEAD")
        self.by_test: dict[str, list[dict]] = {}
        self._same: dict[tuple[str, str], bool] = {}
        self._head_code: str | None = None
        self.known_path = self.path.with_name("tests.json")
        self.known_code: str | None = None
        self.known = self.read_known()  # the last discovery's ids: the journal keeps runs of tests that are gone
        self.groups_path = self.path.with_name("groups.json")
        self.by_group: dict[str, dict] = {}  # the last cost of each group
        self.actuality = Actuality(self.path.parent)
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                rec = journal_record(line)
                if rec:
                    self.by_test.setdefault(rec["test"], []).append(rec)
        self.by_group = self.read_groups()

    def same_code(self, commit: str) -> bool:
        return same_code(commit, self.head, self.globs, self._same)

    def head_code(self) -> str:
        """HEAD's tree hash without ignored files (cache: a run of many tests asks once)."""
        if self._head_code is None:
            self._head_code = tree_code(self.head, self.globs)
        return self._head_code

    def state(self, test_id: str) -> str:
        """passed / skipped / failed / missing on HEAD; stale: runs only on other code; never: no runs."""
        runs = self.by_test.get(test_id, [])
        code = self.head_code() if any("code" in r for r in runs) else None
        for rec in reversed(runs):
            if (rec["code"] == code) if "code" in rec else self.same_code(rec["commit"]):
                return rec["result"]
        return "stale" if runs else "never"

    def proven(self, test_id: str) -> bool:
        return self.state(test_id) in OK

    def measure(self, tests: list[Test], limits: dict[str, float]) -> list[Test]:
        """The tests with their speed measured from their runs."""
        for t in tests:
            t.speed = measure(self.by_test.get(t.id, []), limits)
        return tests

    def append(self, results: dict[str, dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        at = time.strftime("%Y-%m-%dT%H:%M:%S")
        code = self.head_code()
        with self.path.open("a", encoding="utf-8") as f:
            for tid, r in results.items():
                rec = {"test": tid, "commit": self.head, "code": code, "result": r["result"],
                       "seconds": r.get("seconds"), "at": at}
                if "multiplier" in r:
                    rec.update(load=r["load"], multiplier=r["multiplier"])
                if r.get("moved"):
                    rec.update(moved=r["moved"], speed=r["speed"])
                if r.get("shuffled"):  # a filler test run again alone: what it gave in the shuffled order
                    rec.update(shuffled=r["shuffled"], **{k: True for k in ("order_dependent", "flaky") if r.get(k)})
                f.write(json.dumps(rec) + "\n")

    def read_known(self) -> list[str] | None:
        """The tests the last discovery listed and the tree it listed them on, or None without the file (a clone
        that never ran a tests command, or a list from another tree: a branch may list fewer tests)."""
        try:
            data = json.loads(self.known_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        ids = data.get("tests") if isinstance(data, dict) else data
        if not isinstance(ids, list):
            return None
        self.known_code = data.get("code") if isinstance(data, dict) and isinstance(data.get("code"), str) else None
        return [i for i in ids if isinstance(i, str)]

    def keep_known(self, ids: list[str]) -> None:
        """Remembers what discovery listed and the tree it listed it on: status counts these there, so a test
        removed from the sources stops counting (its runs stay in the journal) and another branch's shorter list
        is not believed at this head. A read-only clone keeps the old list."""
        ids = sorted(set(ids))
        if not ids:
            return
        code = self.head_code()
        if ids == self.known and code == self.known_code:
            return
        try:
            replace_json(self.known_path, {"commit": self.head, "code": code, "tests": ids})
        except OSError:
            return
        self.known, self.known_code = ids, code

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
        replace_json(self.groups_path, kept)


def replace_json(path: Path, data) -> None:
    """The file replaced whole: a reader never sees it torn."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    for attempt in range(10):  # a reader holding the file open can refuse the replace for a moment (Windows)
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.05)


def number(v) -> float:
    """An actuality read from the file: a number in 0..1, anything else 0."""
    return min(1.0, max(0.0, float(v))) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


class Actuality:
    """Each test's actuality 0..1 per branch, in actuality.json: {BRANCH: {"tests": {ID: N}, "ran": [ID, ...]}}.
    ran: the tests a finished run set on the branch since its last merge. A test the file does not hold is at 0. Every
    change is made under an OS lock and replaces the file whole (runs in other slots of the clone change it too)."""

    def __init__(self, folder: Path):
        self.path = folder / "actuality.json"
        self.lock = folder / "actuality.lock"

    def read(self) -> dict:
        try:
            got = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {b: v for b, v in got.items() if isinstance(v, dict)} if isinstance(got, dict) else {}

    def of(self, branch: str) -> dict[str, float]:
        tests = self.read().get(branch, {}).get("tests")
        return {t: number(v) for t, v in tests.items()} if isinstance(tests, dict) else {}

    @contextlib.contextmanager
    def changing(self):
        with locked(self.lock):
            data = self.read()
            yield data
            replace_json(self.path, data)

    def finished(self, branch: str, ids: list[str]) -> None:
        """A finished run of these tests on the branch: each at 1."""
        if branch and ids:
            with self.changing() as data:
                ran(data, branch, ids)

    def merged(self, branch: str, into: str, decay: float, keep: bool = False) -> tuple[int, int]:
        """(the tests handed in, the tests decayed); refused when `branch` is neither a branch nor in the file (a
        typo would merge nothing and say nothing)."""
        with self.changing() as data:
            if branch not in data and not is_branch(branch):
                raise TestsError(f"no branch {branch} and no runs kept for it")
            handed = len(entry(data, branch)["ran"])
            return handed, merge(data, branch, into, decay, keep)


def entry(data: dict, branch: str) -> dict:
    """The branch's record in the file, made well-formed."""
    e = data.setdefault(branch, {})
    if not isinstance(e.get("tests"), dict):
        e["tests"] = {}
    if not isinstance(e.get("ran"), list):
        e["ran"] = []
    return e


def ran(data: dict, branch: str, ids: list[str]) -> None:
    e = entry(data, branch)
    for tid in ids:
        e["tests"][tid] = 1.0
    e["ran"] = sorted(set(e["ran"]) | set(ids))


def merge(data: dict, branch: str, into: str, decay: float, keep: bool = False) -> int:
    """`branch` merged into `into`: each test that ran on `branch` since its last merge at the higher of the two (what
    `branch` holds beyond its runs came from earlier merges and is handed in already); with a decay (a merge into the
    dev branch) every other test then loses it, floor 0; without, `into` takes over the runs (a task's runs count for
    its chain), unless `branch` is kept (a sync from dev). Then `branch`'s record goes (its runs are handed in; a
    reused name starts at 0), unless `keep` (the dev and staging branches live on): then only its runs are handed
    in. The tests decayed."""
    if branch == into:
        raise TestsError(f"{branch} merged into itself")
    src, dst = entry(data, branch), entry(data, into)
    handed, decayed = set(src["ran"]), 0
    for tid in handed:
        dst["tests"][tid] = max(number(dst["tests"].get(tid)), number(src["tests"].get(tid, 1.0)))
    if decay:
        for tid, v in dst["tests"].items():
            if tid not in handed and number(v) > 0:
                dst["tests"][tid] = round(max(0.0, number(v) - decay), 3)
                decayed += 1
    elif not keep:  # from dev or staging it is a sync: their runs are not the branch's
        dst["ran"] = sorted(set(dst["ran"]) | handed)
    if keep:
        src["ran"] = []
    else:
        del data[branch]
    return decayed


def is_branch(name: str) -> bool:
    """A local branch or origin's."""
    return any(git("rev-parse", "--verify", "--quiet", ref, check=False)
               for ref in (f"refs/heads/{name}", f"refs/remotes/origin/{name}"))


def current_branch() -> str:
    """The checked-out branch; empty on a detached HEAD."""
    return git("symbolic-ref", "--short", "-q", "HEAD", check=False)


def dev_branch(which: str = "dev") -> str:
    """The project's dev branch (which: or its staging branch)."""
    import pr
    try:
        return pr.project_branch(ROOT, which)
    except pr.PrError as e:
        raise TestsError(str(e))


def select(tests: list[Test], tags: list[str], nots: list[str], mine: set[str] | None, ids: list[str] = (),
           new_free: bool = False, perma: set[str] = frozenset()) -> list[Test]:
    """mine: only the task's tests (--task: task_tests), None: no such filter. new_free: an unmeasured test has no
    speed (as the task's own tests), so no speed selection hides it. perma: perma red tests, left out unless the
    task's own or named with --id."""
    unknown = set(ids) - {t.id for t in tests}
    if unknown:
        raise TestsError(f"no such tests: {', '.join(sorted(unknown))} (`run tests list` shows the ids)")
    out = []
    for t in tests:
        eff = t.effective_tags(own=new_free or (mine is not None and t.id in mine))
        if all(x in eff for x in tags) and not any(x in eff for x in nots) and (mine is None or t.id in mine) \
                and (not ids or t.id in ids) and (t.id not in perma or t.id in (mine or ()) or t.id in ids):
            out.append(t)
    return out


def hidden_new(tests: list[Test], chosen: list[Test], tags: list[str], nots: list[str], mine: set[str] | None,
               ids: list[str], perma: set[str] = frozenset()) -> str:
    """The line for unmeasured tests the selection left out only for counting as very-slow; empty when none."""
    picked = {t.id for t in chosen}
    new = [t for t in select(tests, tags, nots, mine, ids, new_free=True, perma=perma)  # --id may name measured ones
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
    """One `run`: its budget of clean seconds (machine_load.Budget: spent at the machine's load, sampled while the run
    goes) and the limits; when the budget is spent every adapter still running is killed."""

    def __init__(self, budget: float | None, limits: dict[str, float], cap: float = machine_load.CAP,
                 clock: "machine_load.Budget | None" = None, tick: float = machine_load.TICK):
        self.budget = budget
        self.limits = limits
        self.cap = cap
        self.over = threading.Event()
        self.unordered: set[str] = set()  # adapters whose report did not say the order of the ids was kept
        self.clock = None if budget is None else clock or machine_load.Budget(budget, cap)
        self.lock = threading.Lock()  # an adapter starts only while the budget lasts; spent: every one is killed
        self.procs: set[subprocess.Popen] = set()
        self.done = threading.Event()
        self.ticker = None
        if self.clock is not None:
            self.ticker = threading.Thread(target=self.spend, args=(tick,), daemon=True)
            self.ticker.start()

    def spend(self, tick: float) -> None:
        """The budget's clock: a load sample every tick, sooner when less is left (a clean second takes at least a
        wall second); spent: over, every adapter killed."""
        left = self.clock.left()
        while not self.done.wait(min(tick, max(left, 0.01))):
            left = self.clock.tick()
            if left <= 0:
                with self.lock:
                    self.over.set()
                    for p in list(self.procs):
                        kill_tree(p)
                return

    def finish(self) -> None:
        """The clock stops (once); the verdict counts the run up to now."""
        if self.done.is_set():
            return
        self.done.set()
        if self.ticker is not None:
            self.ticker.join()
            if not self.over.is_set():
                self.clock.tick()

    def left(self) -> float | None:
        """The clean seconds the budget has left (None: no budget)."""
        return None if self.clock is None else self.clock.left()

    def start(self, args: list[str], folder: Path, **extra) -> subprocess.Popen | None:
        """An adapter started; None when the budget is spent."""
        with self.lock:
            if self.over.is_set():
                return None
            p = subprocess.Popen(args, cwd=folder, **extra)
            self.procs.add(p)
            return p

    def call(self, folder: Path, adapter: str, tests: list[Test]) -> tuple[dict[str, dict], dict[str, dict]]:
        """The adapter of `folder` on the tests: (the tests' results, the groups' times by group id). Over the budget:
        killed, the tests it did not report time out."""
        got = {}
        if not self.over.is_set():
            with tempfile.TemporaryDirectory() as d:
                ids, report = Path(d) / "ids.txt", Path(d) / "report.json"
                ids.write_text("".join(t.local_id + "\n" for t in tests), encoding="utf-8")
                script = folder / tests[0].path
                extra = {} if os.name == "nt" else {"start_new_session": True}
                p = self.start([sys.executable, str(script), "run", str(ids), str(report)], folder, **extra)
                if p is not None:
                    p.wait()  # the clock kills it when the budget is spent
                    with self.lock:
                        self.procs.discard(p)
                try:
                    got = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}
                except ValueError:
                    got = {}
        if got.pop(ORDERED_KEY, None) is not True:
            self.unordered.add(adapter)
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
            out[t.id] = self.judge(t, r)
        return out, walls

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
    return t.limit(limits)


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


def pick(pool: list[Test], actual: dict[str, float], cost, prep, left: float, rng: random.Random) -> list[Test]:
    """The filler's tests, in the order picked: the lowest actuality first (ties in random order), then other tests of
    its group, lowest first, while they fit in FILL_GROUP of the time left; the rest of that group is passed over;
    then the next lowest test outside it, and so on while the time lasts. cost(test): its time; prep(test): its
    group's preparation, counted on the first test picked of a group. Fewer than FILL_MIN picked: the next pick is
    taken whether it fits or not (the window grows for it); group mates over the cap make up the minimum only when no
    other test is left."""
    order = sorted(pool, key=lambda t: (actual.get(t.id, 0.0), rng.random()))
    picked, seen = [], set()
    for first in order:
        if first.id in seen:
            continue
        seen.add(first.id)
        need = cost(first) + prep(first)
        if need > left and len(picked) >= FILL_MIN:
            continue
        picked.append(first)
        left -= need
        room = FILL_GROUP * max(left, 0.0)
        for t in order:
            if t.group_id != first.group_id or t.id in seen:
                continue
            seen.add(t.id)
            if cost(t) <= room:
                picked.append(t)
                room -= cost(t)
                left -= cost(t)
    taken = {t.id for t in picked}
    picked += [t for t in order if t.id not in taken][:max(0, FILL_MIN - len(picked))]
    return picked


def filler_pool(tests: list[Test], chosen: list[Test], perma: set[str] = frozenset()) -> list[Test]:
    """What the filler picks from: the tests not selected, measured and not very-slow, classified, not perma red."""
    ids = {t.id for t in chosen} | set(perma)
    return [t for t in tests if t.id not in ids and t.speed.name not in (None, SPEED[-1]) and not t.problems()]


def fill(pool: list[Test], runs: "Runs", run: Run, rng: random.Random) -> Run | None:
    """The filler: after the selected tests, the time `run` has left goes to tests of `pool` by pick(), in a shuffled
    order. Recorded like any run; prints its section (FILLER); never changes the exit code. Its window (None: no
    test to fill with)."""
    dev = dev_branch()
    cost = lambda t: estimate(t, runs, run.limits)  # noqa: E731
    if run.clock is not None:  # the report after the selected tests is the run's time too, as is the pick below
        run.clock.tick()
    left = run.left() or 0.0
    picked = pick(pool, runs.actuality.of(dev), cost, lambda t: overhead(t, runs), left, rng)
    if not picked:
        print(f"{FILLER}{runs.head}: no test to fill with")
        return None
    need = sum(map(cost, picked)) + sum(overhead(g[0], runs) for g in by_group(picked))
    if run.clock is not None:
        run.clock.tick()
        left = run.left() or 0.0
        run.clock.grow(max(0.0, need - left))  # the verdict names it: "of Bs + Gs for the filler"
    window = Run(max(left, need), run.limits, run.cap)
    grown = f"; the window grows by {need - left:.1f}s for {FILL_MIN} tests" if need > left else ""
    rng.shuffle(picked)
    print(f"filler: {len(picked)} test(s) by the lowest actuality on {dev}, shuffled{grown}", flush=True)
    try:
        results, walls = execute(picked, runs, window, clean=True)
        costs = group_costs(results, picked, walls)  # the shuffled call's: a rerun below is not its group's time
        ordered = {t.adapter: t.adapter not in window.unordered for t in picked}  # the shuffled call's word
        for t in picked:  # alone, in no order but its own, without the parallel window's load: this result counts
            first = results[t.id]
            if first["result"] in ("failed", TOO_SLOW):
                again = None if window.over.is_set() else window.call(ROOT, t.adapter, [t])[0][t.id]
                results[t.id] = confirmed(first, again, ordered[t.adapter])
    finally:
        window.finish()
    moved = settle(picked, runs, run.limits, results)
    report_moved(moved, runs, changed=[])
    keep_run(runs, picked, results, costs)
    for line in filler_lines(runs.head, [t.id for t in picked], results):
        print(line)
    return window


def confirmed(first: dict, again: dict | None, ordered: bool) -> dict:
    """A filler test's result in the shuffled window (failed or too-slow) and its run alone (None: the window had
    ended) -> the result to keep. The run alone counts. A too-slow nothing confirmed alone is dropped like a killed
    test (a moment of load is no finding); a failure stays a failure, with no verdict on the order. Failed and then
    passed alone: order-dependent when the adapter kept the shuffled order, else flaky."""
    if again is None or again["result"] == TIMEOUT:
        return {"result": TIMEOUT, "unconfirmed": TOO_SLOW} if first["result"] == TOO_SLOW else first
    verdict = {"order_dependent" if ordered else "flaky": True} if first["result"] == "failed" and again[
        "result"] in OK else {}
    return {**again, "shuffled": first["result"], **verdict}


def filler_lines(head: str, ids: list[str], results: dict[str, dict]) -> list[str]:
    """The filler's section: `filler at COMMIT: counts (never red)`, then a line per test to fix."""
    lines = []
    for tid in ids:
        r = results[tid]
        if r.get("order_dependent"):
            lines.append(f"  order-dependent: {tid} (failed in the shuffled order, passed alone)")
        elif r.get("flaky"):
            lines.append(f"  flaky: {tid} (failed with the others, passed alone; its runner ignores the order)")
        elif r["result"] == "failed":
            lines.append(f"  failed: {tid}")
        elif r["result"] == TOO_SLOW:
            lines.append(f"  too-slow: {tid}{why_slow(r)}")
    unconfirmed = sum(results[tid].get("unconfirmed") == TOO_SLOW for tid in ids)
    killed = sum(results[tid]["result"] == TIMEOUT for tid in ids) - unconfirmed
    ran = len(ids) - killed - unconfirmed
    counts = [f"{ran} ran" + (", all passed" if ran and not lines else "")]
    if lines:
        counts.append(f"{len(lines)} to fix")
    if killed:
        counts.append(f"{killed} not run: the window ended (actuality kept)")
    if unconfirmed:
        counts.append(f"{unconfirmed} too-slow not confirmed alone: the window ended (not recorded, actuality kept)")
    return [f"{FILLER}{head}: {', '.join(counts)} (never red)", *lines]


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


def last_run(recs: list[dict]) -> dict | None:
    """The test's latest run in the journal, on any commit or branch of the clone (the journal is shared by its
    worktrees): {result, commit, at, seconds}; None when it never ran. `at` is local time without a zone."""
    if not recs:
        return None
    r = recs[-1]
    return {"result": r["result"], "commit": r["commit"], "at": r.get("at"), "seconds": r.get("seconds")}


def cmd_list(tests: list[Test], runs: Runs, as_json: bool = False, branch: str | None = None) -> int:
    """branch: whose actuality is shown (default: the dev branch)."""
    branch = branch or dev_branch()
    actual = runs.actuality.of(branch)
    if as_json:
        print(json.dumps([{"id": t.id, "file": t.file, "tags": sorted(t.tags), "group": t.group_id,
                           "group_size": t.group_size, "speed": t.speed.name, "median": t.speed.median,
                           "measured": t.speed.runs,
                           "state": runs.state(t.id), "runs": len(runs.by_test.get(t.id, [])),
                           "last": last_run(runs.by_test.get(t.id, [])), "problems": t.lint(),
                           "actuality": actual.get(t.id, 0.0), "branch": branch} for t in tests]))
        return 0
    for t in tests:
        n = len(runs.by_test.get(t.id, []))
        problems = t.lint()  # once per test: it sorts and joins
        mark = f"  UNCLASSIFIED: {'; '.join(problems)}" if problems else ""
        group = f"group {t.group}  " if t.group else ""
        print(f"{t.id}  {t.speed.text()}  [{' '.join(sorted(t.tags))}]  {group}{runs.state(t.id)}, "
              f"{n} run{'s' * (n != 1)}, actuality {actual.get(t.id, 0.0):g} on {branch}{mark}")
    print(f"{len(tests)} test{'s' * (len(tests) != 1)}")
    return 0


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
    """A draft task to make the moved test faster (bundle tasks), unless one with its title is not finished yet:
    what was done. Under `lock`: runs in several slots of one clone see the same move."""
    if not (HERE / "tasks.py").exists():
        return "make it faster (no tasks bundle for a task)"
    env = {k: v for k, v in os.environ.items() if k != "ECHO_TASK_SCOPE"}  # echo makes it, outside any agent's chain

    def tasks(*args: str):
        r = subprocess.run([sys.executable, str(ECHO / "echo.py"), "run", "tasks", *args, "--json"], cwd=ROOT,
                           capture_output=True, text=True, encoding="utf-8", env=env)
        if r.returncode != 0:
            raise TestsError(f"tasks {args[0]}: {(r.stderr or r.stdout).strip()}")
        return json.loads(r.stdout)

    title = FASTER.format(t.id)
    try:
        with locked(lock):
            same = [x for x in tasks("list") if x["title"] == title and x["status"] not in ("done", "dropped")]
            if same:
                return f"task #{same[0]['id']} is already there"
            made = tasks("add", title, "--tier", FASTER_TIER, "--label", "tests", "--body", faster_body(t, before, after, commit))
            return f"draft task #{made['id']}: {title}"
    except (TestsError, ValueError, KeyError) as e:
        return f"no task made: {e}"


def faster_body(t: Test, before: Speed, after: Speed, commit: str) -> str:
    return (f"Test {t.id} ({t.file}) moved from {before.name} to {after.name} at commit {commit}: the median of its "
            f"last {after.runs} load-adjusted times is {after.median:.2f}s, over the {before.name} limit. Make the "
            "test (or the code it runs) faster so that it is back in its speed; never move a test to a slower speed "
            "by hand (speeds are measured, `python _echo/echo.py run tests list` shows them).")


def report_moved(moved: list[tuple], runs: Runs, changed: list[str]) -> None:
    for t, before, after in moved:
        made = ("; no draft task: this run is not recorded (uncommitted changes), the draft comes with the recorded run"
                if changed else "; " + faster_task(t, before, after, runs.head, runs.path.parent / "faster.lock"))
        if made.startswith("; no task made"):  # the move is recorded: no later run sees it again
            made += (f"; the move is recorded, so add the task yourself: `python _echo/echo.py run tasks add "
                     f"\"{FASTER.format(t.id)}\" --tier {FASTER_TIER} --label tests`")
        print(f"slower: {t.id} moved from {before.name} to {after.text()}{made}")


def keep_run(runs: Runs, tests: list[Test], results: dict[str, dict], costs: list[dict]) -> None:
    """A run on committed code recorded: its results but the ones killed by the budget, its groups' costs, and the
    finished tests' actuality on the current branch."""
    runs.append({tid: r for tid, r in results.items() if r["result"] != TIMEOUT})
    runs.keep_groups(costs, {t.group_id: t.group_size for t in tests})
    runs.actuality.finished(current_branch(), [tid for tid, r in results.items() if r["result"] in FINISHED])


def cmd_run(tests: list[Test], runs: Runs, force: bool, budget: float | None = None,
            pool: list[Test] | None = None, rng: random.Random | None = None) -> int:
    """pool: the tests the filler picks from (--fill), None: no filler."""
    if importlib.util.find_spec("psutil") is not None:
        close(NO_PSUTIL)  # psutil is importable again: an open "psutil is missing" problem is stale
    bad = unclassified(tests)
    if bad:
        raise TestsError("tests without classification; tag them first:\n  " + "\n  ".join(bad))
    todo = [t for t in tests if force or not runs.proven(t.id)]
    if len(todo) < len(tests):
        print(f"{len(tests) - len(todo)} test(s) already passed on this code; not run again (--force runs them)")
    if not todo and pool is None:
        return 0
    changed = dirty(runs.globs)
    cfg = settings()
    run = Run(budget, limits_of(cfg), load_cap(cfg))
    try:
        code = run_selected(todo, runs, run, changed, verdict=pool is None) if todo else 0
    finally:
        run.finish()  # the filler takes the clean seconds left
    if pool is None:
        return code
    window = None
    if changed:
        print("no filler: uncommitted changes (nothing it ran would be recorded)")
    elif run.over.is_set():
        print("no filler: the selected tests went over the budget")
    else:
        window = fill(pool, runs, run, rng or random.Random())
    if run.clock is not None:  # one verdict, after the filler: what the whole run spent
        if window is not None and window.clock is not None:
            run.clock.absorb(window.clock)
        print(run.clock.verdict() + ("; the filler's window included" if window is not None else ""))
    return code


def run_selected(todo: list[Test], runs: Runs, run: Run, changed: list[str], verdict: bool = True) -> int:
    """The selected tests run, reported and recorded: the exit code. verdict: the budget's line ends the report
    (False: the caller prints it after the filler)."""
    results, walls = execute(todo, runs, run, clean=not changed)
    run.finish()
    moved = settle(todo, runs, run.limits, results)
    bad = {tid: r for tid, r in results.items() if r["result"] not in OK}
    for tid, r in results.items():
        if r.get("under_load") and not r.get("moved"):
            print(f"passed only under load: {tid}{why_slow(r)}")
    report_moved(moved, runs, changed)
    for tid, r in bad.items():
        print(f"{r['result']}: {tid}{why_slow(r) if r['result'] == TOO_SLOW else ''}")
    if any(r["result"] == TOO_SLOW for r in bad.values()):
        print("note: too-slow is over the limit of the speed after the test's measured one. One run over it can be "
              "noise (the speed did not move): run it again. When it stays over, make the test (or the code it "
              "runs) faster; its speed is measured from its runs, never set by a tag")
    print(f"{len(results) - len(bad)} passed or skipped, {len(bad)} failed or not run")
    costs = group_costs(results, todo, walls)
    print_costs(costs)
    for line in unscaled(todo, results):
        print(line)
    if run.over.is_set():
        print(f"over budget: the run spent its {run.budget:g}s of clean time and was killed")
        slowest = sorted(((r["seconds"], tid) for tid, r in results.items()
                          if isinstance(r.get("seconds"), (int, float))), reverse=True)[:10]
        if slowest:
            print("slowest: " + ", ".join(f"{tid} {sec:.1f}s" for sec, tid in slowest))
    if verdict and run.clock is not None:
        print(run.clock.verdict())
    if changed:
        print(f"not recorded: uncommitted changes ({', '.join(changed[:5])}{', ...' if len(changed) > 5 else ''}); "
              "commit and run again to prove these tests")
    else:
        keep_run(runs, todo, results, costs)
    return 3 if run.over.is_set() else 1 if bad else 0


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
        problems.add(text, source="tests", echo=True, kind=prefix)
    return True


def close(prefix: str) -> bool:
    """Close every open problem whose text starts with `prefix` (the cause went away: psutil is importable
    again); False without the problems bundle."""
    try:
        import problems
    except ImportError:
        return False
    for p in problems.items():
        if (p.get("text") or "").startswith(prefix):
            problems.close([p["id"]])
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


def bounded(cmd: list[str], timeout: float) -> tuple[int, str, str] | None:
    """`cmd` from the repo root with its whole process tree killed at `timeout`. None: no answer in time. The pipes
    are read after the kill: a child the adapter started (dotnet's MSBuild, VBCSCompiler) holds them, and waiting for
    the read first is no bound at all."""
    extra = {} if os.name == "nt" else {"start_new_session": True}
    p = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         encoding="utf-8", errors="replace", **extra)
    try:
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out, err
    except subprocess.TimeoutExpired:
        kill_tree(p)
        p.communicate()
        return None


def check_bound() -> float:
    """The bound `adapter check` gives the one test it runs: the very-slow limit plus a minute, so a legal test is
    not cut off."""
    return limits_of(settings())["very-slow"] + 60.0


def cmd_adapter_check(name: str) -> int:
    """`adapter check NAME`: the adapter answers its contract (`list` and `run`); says what is wrong."""
    found = [p for p in adapters() if p.stem == name]
    if not found:
        print(f"tests: no adapter {name} in " + " or ".join(f"{rel(d)}/" for d in adapter_dirs()), file=sys.stderr)
        return 1
    path = found[0]
    problems: list[str] = []
    items: list[dict] = []
    listed = bounded([sys.executable, str(path), "list"], LIST_TIMEOUT)
    if listed is None:
        problems.append(f"list: no answer in {LIST_TIMEOUT:g}s (a list that waits on stdin, on a lock or on a build?)")
    elif listed[0] != 0:
        problems.append(f"list: exit {listed[0]}: {(listed[2] or listed[1]).strip()}")
    else:
        try:
            printed = json.loads(listed[1])
        except ValueError as e:
            problems.append(f"list: stdout is not JSON: {e}")
            printed = None
        if printed is not None and not isinstance(printed, list):
            problems.append(f"list: JSON is {type(printed).__name__}, not a list of tests")
        items = [it for it in printed if isinstance(it, dict)] if isinstance(printed, list) else []
        if isinstance(printed, list) and len(items) != len(printed):
            problems.append(f"list: {len(printed) - len(items)} item(s) are not objects")
    ids: list[str] = []
    for i, it in enumerate(items):
        tid = it.get("id")
        if not isinstance(tid, str) or not tid.strip():
            problems.append(f"list: item {i} has no id")
            continue
        ids.append(tid)
        f = it.get("file")
        if not isinstance(f, str) or not f.strip():
            problems.append(f"list: {tid}: no file (the test's file from the repo root)")
        elif Path(f).is_absolute() or f.startswith("/") or "\\" in f or Path(f).as_posix() != f:
            problems.append(f"list: {tid}: file {f!r} is not repo-relative with forward slashes (e.g. "
                            "'tests/test_x.py')")
        elif not (ROOT / f).exists():
            problems.append(f"list: {tid}: no such file: {f}")
        if "tags" in it and not (isinstance(it["tags"], list) and all(isinstance(t, str) for t in it["tags"])):
            problems.append(f"list: {tid}: tags must be a list of strings")
        if "group" in it and not isinstance(it["group"], str):
            problems.append(f"list: {tid}: group must be a string")
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        problems.append(f"list: id {dup} is listed {ids.count(dup)} times; an id names one test")
    ran = ""
    if items and ids:
        problems += check_run(path, ids[0])
        ran = f", run {ids[0]}"
    if problems:
        for p in problems:
            print(f"adapter {name} ({rel(path)}): {p}", file=sys.stderr)
        return 1
    print(f"adapter {name} ({rel(path)}): list {len(ids)} test(s){ran}: the contract holds")
    return 0


def check_run(path: Path, tid: str) -> list[str]:
    """`NAME.py run` of one test: writes REPORT in the contract's format; what is wrong with it."""
    bound = check_bound()
    with tempfile.TemporaryDirectory() as d:
        ids, report = Path(d) / "ids.txt", Path(d) / "report.json"
        ids.write_text(tid + "\n", encoding="utf-8")
        got = bounded([sys.executable, str(path), "run", str(ids), str(report)], bound)
        if got is None:
            return [f"run {tid}: no report in {bound:g}s (a test that waits on stdin, on a lock or on a build?)"]
        if got[0] != 0:
            return [f"run {tid}: exit {got[0]}: {(got[2] or got[1]).strip()}"]
        if not report.exists():
            return [f"run {tid}: wrote no report ({report.name})"]
        try:
            got = json.loads(report.read_text(encoding="utf-8"))
        except ValueError as e:
            return [f"run {tid}: the report is not JSON: {e}"]
    if not isinstance(got, dict):
        return [f"run {tid}: the report is {type(got).__name__}, not an object"]
    problems = []
    result = got.get(tid)
    if not isinstance(result, dict):
        problems.append(f"run {tid}: the report has no result for the id it was given")
    else:
        if result.get("result") not in OK + ("failed",):
            problems.append(f"run {tid}: result {result.get('result')!r} is not one of {', '.join(OK + ('failed',))}")
        if not isinstance(result.get("seconds"), (int, float)):
            problems.append(f"run {tid}: no seconds (a number)")
    if ORDERED_KEY in got and not isinstance(got[ORDERED_KEY], bool):
        problems.append(f"run {tid}: {ORDERED_KEY} must be true or false")
    groups = got.get(GROUPS_KEY)
    if groups is not None and not (isinstance(groups, dict) and all(
            isinstance(w, dict) and isinstance(w.get("seconds"), (int, float)) for w in groups.values())):
        problems.append(f"run {tid}: {GROUPS_KEY} must be {{GROUP: {{\"seconds\": N[, \"setup\": N]}}}}")
    return problems


def cmd_merged(branch: str, into: str, conflicts: bool, no_decay: bool = False) -> int:
    """no_decay: the branch is no merge into dev, only runs handed in (a tests refresh run on its own branch)."""
    if not is_branch(into):
        raise TestsError(f"no branch {into} to merge into")
    common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir"))
    lasting = {dev_branch(), dev_branch("staging")}
    decay = (DECAY_CONFLICTS if conflicts else DECAY) if into == dev_branch() and not no_decay else 0.0
    handed, decayed = Actuality(common / "echo-tests").merged(branch, into, decay, keep=branch in lasting)
    print(f"actuality: {branch} merged into {into}: {handed} test(s) run on it handed in, at the higher of the two"
          + (f"; {decayed} test(s) that did not run on {branch} lost {decay:g}" if decay else
             " (no decay: " + ("--no-decay" if no_decay else "not the dev branch") + ")"))
    return 0


def ref_of(name: str) -> str | None:
    """origin's branch when the clone has one (what the team sees), else the local branch; None without either."""
    from echo_lib import gitinfo
    return gitinfo.branch_ref(ROOT, name)


def journal_state(runs: "Runs", code: str, ids: list[str], codes: "CodeCache") -> dict:
    """What the journal proves at the tree `code`: green (every test it knows passed there), red (some failed or went
    over their limit), stale (a test has no run at it, or the journal knows no test at all). A skipped run is not
    proof, as actuality reads it. The newest run at the head's tree is the one that counts, whatever ran after it on
    other branches: a run elsewhere proves nothing here (same rule as `Runs.state`)."""
    failed, over, stale = [], [], []
    for tid in ids:
        rec = next((r for r in reversed(runs.by_test.get(tid, []))
                    if ((r["code"] == code) if "code" in r else codes.of(r["commit"]) == code)), None)
        if rec is None or rec["result"] == "skipped":
            stale.append(tid)
        elif rec["result"] == "failed":
            failed.append(tid)
        elif rec["result"] == TOO_SLOW:
            over.append(tid)
    n = len(ids)
    if failed or over:
        return {"state": "red", "tests": n, "failed": len(failed), "over": len(over), "stale": len(stale)}
    if stale or not n:
        return {"state": "stale", "tests": n, "failed": 0, "over": 0, "stale": len(stale) or n}
    return {"state": "green", "tests": n, "failed": 0, "over": 0, "stale": 0}


def head_item(branch: str, ref: str, verdict: dict) -> dict:
    """One card for a head: `tests dev @abc1234`, then green/red/stale and how many tests."""
    n = verdict["tests"]
    if verdict["state"] == "green":
        detail = f"{n} test(s) passed at this code"
    elif verdict["state"] == "red":
        if verdict["failed"] and verdict["over"]:
            detail = f"{verdict['failed']} failed, {verdict['over']} over the limit of {n}"
        elif verdict["failed"]:
            detail = f"{verdict['failed']} of {n} failed"
        else:
            detail = f"{verdict['over']} of {n} over the limit"
    else:
        detail = f"{verdict['stale']} of {n} without proof at this code" if n else "no runs in the journal"
    return {"id": "tests", "title": f"{branch} @{git('rev-parse', '--short', ref)}", "state": verdict["state"],
            "detail": detail}


def cmd_status() -> int:
    """The `echo:status` report (JSON): the tests at the dev and staging heads, and what holds the release (red
    only: stale stays in the card, it does not hold)."""
    globs = ignore_globs()
    runs = Runs(globs)
    codes = CodeCache(runs.path.parent, globs)
    dev, staging = dev_branch(), dev_branch("staging")
    dev_ref, staging_ref = ref_of(dev), ref_of(staging)
    dev_sha = git("rev-parse", dev_ref) if dev_ref else ""
    staging_sha = git("rev-parse", staging_ref) if staging_ref else ""
    dev_code = codes.of(dev_sha) if dev_ref else ""
    staging_code = codes.of(staging_sha) if staging_ref else ""
    dev_ids = (runs.known if runs.known is not None and runs.known_code == dev_code
               else sorted(runs.by_test))
    staging_ids = (runs.known if runs.known is not None and runs.known_code == staging_code
                   else sorted(runs.by_test))
    dev_at = journal_state(runs, dev_code, dev_ids, codes) if dev_ref else None
    staging_at = journal_state(runs, staging_code, staging_ids, codes) if staging_ref else None
    codes.save()
    holds = []
    if dev_ref and staging_ref and dev != staging and dev_at:  # dev has nothing staging lacks: nothing to hold
        ahead = int(git("rev-list", "--count", "--first-parent", f"{staging_ref}..{dev_ref}"))
        if ahead and dev_at["state"] == "red":
            why = ", ".join(([f"{dev_at['failed']} failed"] if dev_at["failed"] else [])
                            + ([f"{dev_at['over']} over the limit"] if dev_at["over"] else []))
            holds.append(f"dev red ({why})")
    reports = [{"stage": "dev", "items": [head_item(dev, dev_ref, dev_at)], "holds": holds}] if dev_at else []
    if staging_at and dev != staging:  # one branch: its head is reported once, under dev
        reports.append({"stage": "staging", "items": [head_item(staging, staging_ref, staging_at)]})
    print(json.dumps(reports))
    return 0


def catalog() -> dict[str, dict]:
    """The owner catalog: {file stem: its record} (base.json as BASE). A file that is no record is an error naming it
    (conflict markers a merge left, a hand edit): the catalog is read whole or not at all."""
    out = {}
    for p in sorted(OWNERS.glob("*.json")) if OWNERS.exists() else []:
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
        except ValueError as e:
            raise TestsError(f"{rel(p)}: not JSON ({e}); fix the file, the owner catalog is read whole")
        if not (isinstance(data, dict) and isinstance(data.get("tests"), list)
                and all(isinstance(t, str) for t in data["tests"])):
            raise TestsError(f"{rel(p)}: no owner record ({{\"tests\": [ID, ...], ...}}); fix the file, the owner "
                             "catalog is read whole")
        out[p.stem] = data
    return out


def owned(cat: dict[str, dict]) -> set[str]:
    """Every test id in a catalog file: base.json's too."""
    return {t for rec in cat.values() for t in rec["tests"]}


def write_owners(name: str, data: dict) -> Path:
    path = OWNERS / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="\n")
    return path


def perma_red() -> dict[str, dict]:
    """The perma red tests: {id: {"since", "why"}}; none without the file. A file that is no such map is an error."""
    path = OWNERS.parent / PERMA
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as e:
        raise TestsError(f"{rel(path)}: not JSON ({e}); fix the file")
    if not (isinstance(data, dict) and all(isinstance(v, dict) for v in data.values())):
        raise TestsError(f"{rel(path)}: no perma red map ({{ID: {{\"since\", \"why\"}}}}); fix the file")
    return data


def write_perma(data: dict[str, dict]) -> Path:
    path = OWNERS.parent / PERMA
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(sorted(data.items())), indent=1) + "\n", encoding="utf-8", newline="\n")
    return path


def cmd_perma(tests: list[Test] | None, action: str | None, ids: list[str], why: str | None, as_json: bool) -> int:
    """The perma red tests: list them, mark (add) or unmark (clear) ids. Not committed."""
    data = perma_red()
    if action == "add":
        unknown = set(ids) - {t.id for t in tests}
        if unknown:
            raise TestsError(f"no such tests: {', '.join(sorted(unknown))} (`run tests list` shows the ids)")
        since = git("rev-parse", "HEAD", check=False)
        path = write_perma({**data, **{i: {"since": since, "why": why} for i in ids}})
        print(f"perma red: {len(ids)} test(s) in {rel(path)}; commit it")
        return 0
    if action == "clear":
        path = write_perma({i: v for i, v in data.items() if i not in ids})
        print(f"perma red: {len(set(ids) & set(data))} test(s) cleared in {rel(path)}; commit it")
        return 0
    files = {t.id: t.file for t in tests or []}
    rows = [{"id": i, "file": files.get(i), "since": v.get("since"), "why": v.get("why")} for i, v in sorted(data.items())]
    if as_json:
        print(json.dumps(rows))
        return 0
    for r in rows:
        print(f"{r['id']}  {r['file'] or '(not listed)'}  since {(r['since'] or '-')[:10]}  {r['why'] or ''}")
    print(f"{len(rows)} perma red test{'s' * (len(rows) != 1)}")
    return 0


def cmd_owners_bind(tests: list[Test], task: int, chain: str | None, ids: list[str]) -> int:
    """These listed tests are the task's from its start: into its file, committed on the current branch."""
    unknown = set(ids) - {t.id for t in tests}
    if unknown:
        raise TestsError(f"no such tests: {', '.join(sorted(unknown))} (`run tests list` shows the ids)")
    old = catalog().get(str(task), {})
    have = set(old.get("tests", []))
    if set(ids) <= have:
        print(f"owners: the {len(ids)} test(s) are #{task}'s already")
        return 0
    path = write_owners(str(task), {"task": task, "chain": chain or old.get("chain"),
                                    "areas": sorted(old.get("areas") or []), "tests": sorted(have | set(ids))})
    git("add", "--", rel(path))
    git("commit", "-q", "-m", f"#{task} tests: bound {len(set(ids) - have)} test(s)", "--", rel(path))
    print(f"owners: {len(set(ids) - have)} test(s) bound to #{task} in {rel(path)}, committed")
    return 0


def cmd_owners(task: int | None, chain: str | None, areas: list[str], as_json: bool) -> int:
    """Each test's owner as the catalog holds it; a filter (all of them together) leaves base.json's tests out."""
    rows = []
    for name, rec in catalog().items():
        mine = name != BASE
        if task is not None and not (mine and rec.get("task") == task):
            continue
        if chain and not (mine and rec.get("chain") in (chain, f"chain/{chain}")):
            continue
        if areas and not (mine and all(a in (rec.get("areas") or []) for a in areas)):
            continue
        rows += [{"id": tid, "task": rec.get("task") if mine else None, "chain": rec.get("chain") if mine else None,
                  "areas": list(rec.get("areas") or []) if mine else []} for tid in rec["tests"]]
    rows.sort(key=lambda r: (r["id"], r["task"] or 0))
    if as_json:
        print(json.dumps(rows))
        return 0
    if not OWNERS.exists():
        print(f"no owner catalog in {rel(OWNERS)}/ yet: `python _echo/echo.py run tests owners base` starts it",
              file=sys.stderr)
    for r in rows:
        print(f"{r['id']}  " + (f"#{r['task']}  {r['chain'] or '-'}  {', '.join(r['areas']) or '-'}"
                                if r["task"] is not None else "base"))
    print(f"{len(rows)} test{'s' * (len(rows) != 1)}")
    return 0


def cmd_owners_base(tests: list[Test]) -> int:
    """Every listed test in no catalog file into base.json: no owner. Not committed: run on the dev branch, by hand."""
    cat = catalog()
    new = {t.id for t in tests} - owned(cat)
    if not new:
        print("owners: every listed test is in the catalog already")
        return 0
    path = write_owners(BASE, {**cat.get(BASE, {}), "tests": sorted(set(cat.get(BASE, {}).get("tests", [])) | new)})
    print(f"owners: {len(new)} test(s) into {rel(path)} (no owner); commit it")
    return 0


def cmd_owners_record(tests: list[Test], task: int, chain: str | None, areas: list[str]) -> int:
    """The listed tests in no catalog file whose file the branch changed since its base are the task's: into its file,
    committed on the current branch. Any other id in no catalog file is not the task's: it stays unowned, named."""
    cat = catalog()
    if BASE not in cat:
        raise TestsError(f"no {rel(OWNERS)}/{BASE}.json: every test would be new; run `python _echo/echo.py run "
                         "tests owners base` on the dev branch and commit it first")
    if not fork_point():
        raise TestsError("no base to compare the branch with (ECHO_PR_BASE or the dev branch): without it no "
                         "new test can be told from an unowned one")
    new, others = unrecorded(tests, cat)
    old = cat.get(str(task), {})
    gone = set(old.get("tests", [])) - {t.id for t in tests}  # the task deleted them
    mine = (set(old.get("tests", [])) | new) - gone
    perma = perma_red()
    cleared = sorted((mine | gone) & set(perma))
    paths, what = [], []
    if new or gone:
        paths.append(write_owners(str(task), {"task": task, "chain": chain or old.get("chain"),
                                              "areas": sorted(set(old.get("areas") or []) | set(areas)),
                                              "tests": sorted(mine)}))
        what += [f"owner of {len(new)} new test(s)"] * bool(new) + [f"{len(gone)} deleted test(s) out"] * bool(gone)
    if cleared:
        paths.append(write_perma({i: v for i, v in perma.items() if i not in cleared}))
        what.append(f"{len(cleared)} test(s) out of perma red")
    if not paths:
        print("owners: no new test on this branch")
    else:
        files = [rel(p) for p in paths]
        git("add", "--", *files)
        git("commit", "-q", "-m", f"#{task} tests: " + "; ".join(what), "--", *files)
        own = f"{rel(OWNERS)}/{task}.json"
        if new:
            print(f"owners: {len(new)} new test(s) of #{task} in {own}, committed: " + ", ".join(sorted(new)))
        if gone:
            print(f"owners: {len(gone)} deleted test(s) out of {own}, committed: " + ", ".join(sorted(gone)))
        if cleared:
            print(f"owners: {len(cleared)} test(s) of #{task} out of perma red, committed: " + ", ".join(cleared))
    if others:
        print(f"{UNOWNED}{len(others)} test(s) in no catalog file and in no file this branch changed, so not "
              f"#{task}'s: {', '.join(others)}; `python _echo/echo.py run tests owners base` on the dev branch gives "
              f"them to {BASE}.json")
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
        if name == "list":
            s.add_argument("--json", action="store_true")
            s.add_argument("--branch")
        s.add_argument("--unmeasured", action="store_true")
        if name == "run":
            s.add_argument("--force", action="store_true")
            s.add_argument("--budget", type=float)
            s.add_argument("--fill", action="store_true")
    s = sub.add_parser("merged")
    s.add_argument("branch")
    s.add_argument("--into", required=True)
    s.add_argument("--conflicts", action="store_true")
    s.add_argument("--no-decay", action="store_true")
    s = sub.add_parser("lint"); s.add_argument("--staged", action="store_true")
    sub.add_parser("deps")
    sub.add_parser("status")
    s = sub.add_parser("adapter").add_subparsers(dest="adapter_cmd", required=True)
    s.add_parser("check", help="run the adapter's `list` and one `run`; says what breaks the contract").add_argument(
        "name", help="an adapter's name: echo-adapters/NAME.py or _echo/scripts/test-adapters/NAME.py")
    s = sub.add_parser("owners", help="the owner catalog: read it (no ACTION), base, record, bind")
    s.add_argument("action", nargs="?", choices=("base", "record", "bind"))
    s.add_argument("--task", type=int)
    s.add_argument("--chain")
    s.add_argument("--area", dest="areas", action="append", default=[])
    s.add_argument("--id", dest="ids", action="append", default=[])
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("perma", help="the perma red tests: list (no ACTION), add, clear")
    s.add_argument("action", nargs="?", choices=("add", "clear"))
    s.add_argument("ids", nargs="*")
    s.add_argument("--why")
    s.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    if args.cmd == "owners" and args.action in ("record", "bind") and args.task is None:
        p.error(f"owners {args.action} needs --task: the task the tests belong to")
    if args.cmd == "owners" and args.action == "bind" and not args.ids:
        p.error("owners bind needs --id: the tests to bind")
    if args.cmd == "perma" and args.action and not args.ids:
        p.error(f"perma {args.action} needs the ids")
    if args.cmd == "perma" and args.action == "add" and not args.why:
        p.error("perma add needs --why: where the test failed and why it is no one's now")
    if args.cmd == "deps":
        return cmd_deps()
    if args.cmd == "run" and args.fill and args.budget is None:
        p.error("--fill needs --budget: the filler fills the time the budget has left")
    try:
        if args.cmd == "status":
            return cmd_status()
        if args.cmd == "merged":
            return cmd_merged(args.branch, args.into, args.conflicts, args.no_decay)
        if args.cmd == "adapter":
            return cmd_adapter_check(args.name)
        if args.cmd == "owners" and not args.action:
            return cmd_owners(args.task, args.chain, args.areas, args.json)
        if args.cmd == "perma" and args.action == "clear":
            return cmd_perma(None, args.action, args.ids, None, False)
        tests = discover()
        if args.cmd == "perma":
            return cmd_perma(tests, args.action, args.ids, args.why, args.json)
        if args.cmd == "owners":
            if args.action == "bind":
                return cmd_owners_bind(tests, args.task, args.chain, args.ids)
            return (cmd_owners_record(tests, args.task, args.chain, args.areas) if args.action == "record"
                    else cmd_owners_base(tests))
        if args.cmd == "lint":
            return cmd_lint(tests, args.staged)
        if not adapters():
            print("no test adapters in " + " or ".join(f"{rel(d)}/" for d in adapter_dirs()) + "; install one "
                  "(e.g. bundle tests-dotnet) or write your own in " + f"{rel(project_adapters())}/")
        never = [t for t in os.environ.get("ECHO_TESTS_NOT", "").split(",") if t.strip()]
        nots = args.nots + never
        runs = Runs(ignore_globs())
        runs.keep_known([t.id for t in tests])
        tests = everything = runs.measure(tests, limits_of(settings()))
        if args.unmeasured:  # each once, with the very-slow limit, whatever a speed selection says
            tests = [t for t in tests if t.speed.name is None]
        if args.task and not (OWNERS / f"{BASE}.json").exists():  # the fallback is the old rule: never silent
            print(NO_CATALOG.format(f"{rel(OWNERS)}/{BASE}.json"), file=sys.stderr)
        own = task_tests(tests) if args.task else set()
        mine = own if args.task else None
        perma = set(perma_red())
        chosen = select(tests, args.tag, nots, mine, args.ids, new_free=args.unmeasured, perma=perma)
        hidden = "" if args.unmeasured else hidden_new(tests, chosen, args.tag, nots, mine, args.ids, perma)
        if hidden:  # never silent: a fresh clone would otherwise select nothing and pass
            print(hidden, file=sys.stderr if args.cmd == "list" else sys.stdout)
        tests = chosen
        if args.cmd == "list":
            return cmd_list(tests, runs, args.json, args.branch)
        if args.cmd == "groups":
            return cmd_groups(tests, runs, args.all)
        if args.cmd == "run":
            return cmd_run(tests, runs, args.force, args.budget,
                           filler_pool(everything, tests, perma) if args.fill else None)
        return cmd_check(tests, runs, argv[1:])
    except TestsError as e:
        print(f"tests: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
