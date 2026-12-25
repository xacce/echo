"""Tests: tags, runs, and proof that the code at HEAD passed them: `python _echo/client/echo.py tests <command>`.

  list  [SELECT] [--json] [--branch B]
                            tests, their measured speed and its median, groups, tags, state on HEAD, number of runs
                            and actuality on branch B (default: the dev branch); --json also each test's group
                            (NAME:GROUP, the test's own id when it has none) and its size, and its last run (result,
                            commit, time) in the journal: any commit, any branch of the clone
  groups [SELECT] [--all]   the cost of the selected tests' groups in their last runs (the costliest, --all: every one)
  run   [SELECT] [--skip-id ID ...] [--force] [--budget SECONDS] [--fill] [--report FILE] [--parallel N]
                            run the selected tests not yet passed on HEAD; exclusive ones alone, one by one, last.
                            In a task's session (ECHO_TASK_SCOPE set: an agent at work) only --id: the tests the
                            agent fixes; the workflow runs the rest after it hands in.
                            --parallel: the most slots it borrows (below), lower than the setting `parallel`; 0: none,
                            the run stays in this folder
                            --budget: the whole run's budget seconds (below; wall seconds by default); spent, the
                            run is killed (exit code 3). `--budget auto`: sized by the tests it runs, each one's
                            too-slow bound, each group's preparation once and a minute (a caller that cannot know
                            the tests at the commit, e.g. ARC's explicit runs)
                            --fill (needs --budget): the time the budget has left after them goes to the filler
                            --skip-id: leave this test out of the selection and the filler's pool (a caller that
                            judged it already, e.g. a sibling's test red before a work's change)
                            --report: write every selected test's outcome as JSON {ID: {result, seconds}} (a
                            missing or skipped test is its own outcome, never passed)
  check [SELECT]            every selected test is classified and passed on HEAD (pr:before runs `check --task`);
                            ECHO_TESTS_EXCUSED={"head": SHA, "start": SHA, "tests": {ID: WHY}} (a pipeline that
                            judged those tests red before the branch's change, at `start`): they do not hold the check
                            and are listed with their why, only while HEAD is `head` and the branch left its base
                            (--base) at `start`; another HEAD or fork point, and the excusal counts for nothing
  lint  [--staged]          every test is classified and has no speed tag (only tests in staged files with --staged;
                            the git pre-commit runs it)
  merged BRANCH --into B [--conflicts] [--no-decay]
                            BRANCH was merged into B: B takes each test's higher actuality; into the dev branch,
                            then every test that did not run on BRANCH loses 0.1 (0.2 with --conflicts; --no-decay:
                            none, for runs on a side branch that merged nothing, e.g. a tests refresh)
  adapter NAME              the adapter answers its contract: `list` prints valid JSON, every test an id and a
                            file, the ids unique; `run` of one test writes its report; says what is wrong. Each
                            call is bounded (list 15s, the test the very-slow limit plus a minute) and its whole
                            tree killed at the bound
  owners [--task N] [--chain C] [--root R] [--area A] [--json]
                            each test's link from the catalog (nothing is run; the adapters are listed only to know
                            which ids still exist, one no adapter lists any more is marked `(no longer listed)`,
                            `listed: false` in --json): the task it is with, its
                            author (the task whose record made it, any record's), why it is linked (`created`, or
                            `required`/`selected` when the task was only given or picked it), the roots of the chains
                            it was made in or the branch of a record from before roots, its areas and the commit it
                            was made at, or `base` (it was there before the catalog); the filters together. `--chain`
                            reads records from before roots by their branch (a note on stderr says so when records
                            with roots exist, --json alike; --root reads them). --json adds each row's `author`,
                            `basis`, `roots` and `commit`
  owners base               every listed test in no catalog file goes into base.json (matt-flow runs it when a chain
                            is merged into dev and commits base.json with the merge; by hand when the catalog ships);
                            base.json ids the adapters no longer list leave it (an adapter error drops nothing)
  owners migrate            records from before roots get the roots of every released chain the tasks store says their
                            task was in (closed ones too) and its areas; `created` stays out (an old test's author is
                            unknown), a file from before roots keeps its `chain`. A record whose task this clone's
                            store does not hold is left as it is (named). Not committed: run it once on the dev branch
                            after the upgrade
  owners record --task N [--area A ...] [--base REF] [--chain C]
                            the tests listed now that are in no catalog file, in a file the branch's own work changed
                            since it left the task's base, and not already in that file at the base (method and class
                            names as words in the file as it was there) are the task's: added to its file with HEAD's
                            commit (`created`), its areas and the roots of the chains going that hold it (the task's
                            work context; --base when given, else the task's chain branches - the `chain:<name>`
                            labels name `chain/<name>` -, else --chain's branch - the base, not a record key -, else
                            the dev branch); committed on the current branch (only that file). A record from before
                            roots or areas gains them when the context has them (its old tests keep no `created`:
                            their author stays unknown). Other ids in no file stay unowned and are named. tasks tells
                            it at a hand-in (`tasks:handed-in`). Ids in the task's file no longer listed (the task
                            deleted them) leave it; the task's tests, and those it deleted, leave perma red (the
                            branch carries that into the dev branch only with its merge)
  owners bind --task N [--chain C] --id ID ...
                            these listed tests are the task's to run from its start: into its file as `required`,
                            committed on the current branch (only that file); --task selects them, whatever their
                            speed (a chain that fixes them). They stay out of `created`: tying a test to a task never
                            rewrites who made it
  perma [--json]            the perma red tests: each with its file (none: no longer listed), since and why
  perma add ID ... --why TEXT
                            mark them perma red (store tests:perma, _echo/data/tests/perma/, in git; not committed)
  perma clear ID ...        take the mark off (not committed)
  red [--json]              the tests marked red on purpose (a chain's test written before the code it proves)
  red add ID ... --why TEXT mark them red (store tests:marks, _echo/data/tests/marks/, in git; not committed): a
                            run and a check expect them red: failed is as expected, passed or skipped is a failure
                            (`failed: ID (marked red, but it passed)`), and a timeout is a failure too (`marked red but
                            timed out: it proves nothing; make it fail within test_timeout`) unless the run's budget
                            killed it or stopped it before it started; the filler never picks them. Under --task a
                            marked test runs only in its owner task's round: its owner catalog file's task on branch
                            task/N, or a new unrecorded test of the branch; other tasks' rounds and chain branches
                            leave it out and say how many. --no-marked leaves every marked test out of a selection
                            (even a named --id), for an ordinary project run. matt-flow's chain end takes every mark
                            off before its tests: there only green passes
  red clear ID ...          take the mark off (not committed)
  flaky [--json]            the flaky tests: each with the records the journal keeps of it
  flaky add ID ... --passed COMMIT [--red COMMIT] --source TEXT
                            record these tests as flaky: red once (at --red, when the source knows the commit), passed
                            at --passed, no code between that explains it; --source says who found it. A record
                            already there (same test, commits and source) is not made twice

SELECT: --tag T (the test has every one), --not T (has none of them), --task (the task's tests by the owner catalog
below: its chain's and its new ones not recorded yet; a test it only edited that another task or base.json owns is
not the task's; without base.json it says so on stderr), --no-marked (leave out every test marked red, even one
named with --id: for a caller that runs an ordinary project selection where a mark must not count), --id ID (only these tests, NAME:ID as `list` prints them;
--ids-file FILE reads a long selection off the command line, one id a line; --allow-missing leaves ids discovery does
not list out and `run` reports them `missing` instead of refusing the batch; an unknown id is an error otherwise),
--own (the named ids count as the task's own tests for speed selection: an unmeasured first run is not hidden, a
measured slow test is still excluded), --base REF (where the branch's own changes start, for --task: the PR's base;
default the dev branch),
ECHO_TESTS_NOT=T,T adds `--not` for each (a pipeline that never runs some speed, e.g. very-slow, sets it for the PR
check; it holds for --id too). A speed selects by the measured speed below. --unmeasured: only the tests without a
measured run, each with the very-slow limit (a fresh clone measures them once); a selection that leaves unmeasured
tests out (they count as very-slow) says how many.

Test deep performance (setting `test_deep_performance`, off by default): everything below about speeds judging or
selecting tests holds only with it on. Off, a speed is a statistic: measured from the journal and shown by `list`,
never a verdict. No too-slow (a passed test passes whatever its time), no selection by speed (a speed in --tag, --not
or ECHO_TESTS_NOT is left out, unmeasured tests are never hidden), no draft "make test ID faster", no moved speeds in
`check`, no load accounting (`load_cap` counts as 1), no group costs after a run; the filler picks from every test
(very-slow and unmeasured too) and `--budget auto` bounds each test by its own bound when setting `test_timeouts`
gives it one, else by `test_timeout`.
Hang bound (setting `test_timeout`, seconds, default 300; 0: none): the adapter gets it as ECHO_TEST_TIMEOUT and stops
a test that runs longer, reporting it `timeout`; echo kills an adapter call that outlives its bound x its tests plus
a minute, and its unreported tests are `timeout`. Such a timeout is a red result like failed, recorded in the journal.
Setting `test_timeouts` gives chosen tests their own bound: {test id or fnmatch glob of ids: seconds} (0: no bound for
those); a test matching none keeps `test_timeout`; when several match, the most specific wins (an exact id over a glob;
among globs the longest pattern). The adapter still gets one bound per call, so echo sends tests with the same bound
together, in a call whose ECHO_TEST_TIMEOUT is that bound and whose kill is that bound x its tests plus a minute, and
splits tests of other bounds into calls of their own. `tests list` shows a test's own bound (`bound` in --json); a test
stopped at its own bound is reported `timeout (its bound N s)`.

Tags are the test framework's categories. Speed is measured, never tagged: fast, medium, slow, very-slow, each a
limit on one test's time: fast 1.5s, medium 5s, slow 15s, very-slow 150s (setting `limits` changes them). A test's
speed is the first whose limit holds the median of its last 5 load-adjusted times (seconds / the load's multiplier, 1
for runs without one, of runs that passed or were too-slow) in the journal; of an even count the lower middle one, so
one outlier never moves a test. A test without such a run is new: it runs with the very-slow limit and that run gives
its speed; until then it selects as very-slow, but as one of the task's own tests (--task) or with --unmeasured it has
no speed, so `--not very-slow` runs it only there. A perma red test (`perma`: it failed outside the responsibility of
whoever ran it) is never selected, nor picked by the filler: only as one of the task's own tests (--task, the task
that fixes it) or named with --id. The runs, so the speeds, are local to the clone: another clone measures its own, a
fresh one starts with every test new (`run --unmeasured` measures them). A speed tag in a source is ignored; `lint`
refuses it and `list` marks it. A passed test fails (too-slow; one such run can be noise: run it again) only over the
limit of the next slower speed, at most 4 x its own (slow: 60s): headroom, so a run under load near its limit is no
red (very-slow and new tests: 150s); every run counts in the median. When the median with this run puts it in a
slower speed it passes and moves there, and on a recorded run echo makes a draft task "make test ID faster" with the
commit (unit tasks; one while it is not finished, under the journal's lock `faster`; when it cannot be made the
output says to add it by hand). `check` lists the tests that moved in runs of the branch's commits. Load accounting
is a project's choice, off by default: setting `load_cap` is 1, limits and the budget are not scaled by the machine's
load. A project that needs it sets `load_cap` to the most a limit may grow, e.g. 5. With it on, the limit grows with
the machine's load by others while the test ran, when its adapter reports that load (machine_load: CPU and disk busy
share u, from psutil counters read when the test starts and ends, its own CPU time left out): too-slow only over
limit x min(cap, 1 / (1 - u)); a run keeping every core busy gets the cap. The output names a test that passed only
thanks to that, and the tests whose limits were not scaled (psutil missing, or an adapter that reports no load, e.g.
dotnet). On a quiet machine the multiplier is 1, so a test really over its limit fails there; a test that is too
slow but always runs under load is not caught (the journal keeps the data).
Load tags, at most one level per resource: cpu-, gpu-, disk- low|mid|high; none means low. perf: the test proves
performance. exclusive: the test runs alone. staging: the test must pass before the dev branch goes into the staging
branch (matt-flow's release task runs it whatever its speed, very-slow too). Other categories are allowed and
ignored.

A test passed on HEAD when its latest run on a commit that differs from HEAD only in ignored files passed (or was
skipped by the framework). Ignored files: setting `ignore`, globs (`*` also matches `/`), default *.md and _echo/*.
Runs on a working tree with other uncommitted changes are not recorded. Runs are kept in the clone store
tests:journal (<git-common-dir>/echo/data/tests/journal/runs.jsonl): local to the clone, shared by its worktrees; each
with its seconds, the load ({"cpu": u, "disk": u}) and the limit's multiplier.

Parallel: on a clean working tree, a run that would take over 30s (by the tests' last times, else their limits)
borrows free prepared slots (unit slots, detached at HEAD) at the same commit, splits the tests between them and this
folder and gives the slots back after. Setting `parallel` caps the slots (default 4, 0: off); `run --parallel N`
lowers this run's cap (0: none): it borrows the smaller of N and the setting, so it never raises the machine's limit.
A killed run (budget)
kills the adapters' whole process trees.

Budget: counts wall seconds by default; with load accounting on (`load_cap` > 1), measured CPU load by other
processes discounts it up to `load_cap` (disk contention does not; without a load sample, e.g. psutil missing, the
wall time counts in full). With it on the run's process samples the load by others (machine_load Budget: every
second, CPU of everything but the run's own process tree, ended processes included; not disk, which has no
per-process split) and each wall second spends 1 / min(cap, 1 / (1 - u)) of the budget, the multiplier the limits
use: an idle machine spends it at wall speed, a loaded one up to cap times slower. The run is killed only when the
budget is spent. A run with a budget ends with its verdict, one line: `budget: Cs clean of Bs spent in Ws wall;
load by others: cpu (mean and peak), the multiplier`; with --fill it comes after the filler and counts its window
too, and the time between (the report, the filler's pick) spends the run's budget before the filler takes what is
left; a window grown for the filler's minimum shows in it: `of Bs + Gs for the filler`.

Groups: tests that share their preparation (a unittest class, a .NET fixture) are one group. A parallel run gives
whole groups to the parts, never part of one (exclusive tests are the exception: each runs alone). A test without a
group is its own. After a run the costliest groups that reported their wall time are printed with their cost: the
wall time against the sum of their tests' times; a group that also reports its setup (what its fixtures take once for
all its tests) is judged by that, else by the difference. Only a group whose tests all passed has a cost. `groups`
shows the last numbers, one per group, kept in the journal (groups.json); a rerun of fewer tests than the group has
updates only the setup. `list --json` gives each test its group's preparation as `setup` (seconds, once for the
group however many of its tests run; 0 when unknown), for a caller that sizes a run's budget.

Actuality: a number 0..1 per test and branch, kept in the journal (actuality.json). A recorded run that finished a
test (passed, failed or too-slow) sets it to 1 on the current branch; a test killed by the budget, skipped or missing,
a run that is not recorded (uncommitted changes) and a detached HEAD (no branch) change nothing. A test the file does
not hold is at 0. Like the runs it is local to the clone: another clone, a colleague's or CI's, has its own. `merged
BRANCH --into B` (called by whoever merged): git ancestry says which commits of BRANCH are in B (matt-flow merges with
--merge, a merge commit), but which tests ran on BRANCH, their results and the per-branch actuality come only from this
clone's journal, so the merge is handed in from there (a squash merge has no ancestry to read, but needs the same
hand-in); each test that ran on BRANCH since its last merge is at the higher of the two on B; when B is the dev branch
every other test then loses 0.1, 0.2
with --conflicts, floor 0 (--no-decay: nothing is lost, for BRANCH that merged no code, such as a refresh run on its
own branch). Merges into other branches never decay; they hand BRANCH's runs on to B (a task's runs count for its
chain), but a merge out of the dev or staging branch (bringing a branch up to date) hands none on. Then BRANCH's
record is dropped: its runs are handed in, its next merge counts only new ones, and a branch name used again starts at
0 (the dev and staging branches keep theirs). A BRANCH that is no branch (local or origin's) and has nothing kept is
refused, as is a B that is no branch.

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

Adapters run the tests of one language or runner. An adapter is a contribution to the point tests:adapters: {"name":
NAME, "command": C}, C a command of the contributing unit (tests-python, tests-dotnet; a project's own through its
local unit). A name is one adapter's: two contributions of one name are an error naming both. Test ids are NAME:ID.
echo calls `<unit> C ...` on its set, in the folder (the worktree or a borrowed slot) it names:
  C list FOLDER             stdout: JSON [{"id": ID, "file": REPO_PATH, "tags": [TAG, ...], "group": G}, ...]
                            or {"tests": [...], "incomplete": WHY}: a listing that could not discover every test
                            says so (an item may carry `"incomplete": true|WHY`, e.g. a module that failed to import
                            stays a runnable failing test); the object form needs WHY (true or a nonblank string);
                            owners/base/record refuse to mark or drop ids on an incomplete listing
                            id: unique in the adapter; file: the test's file from FOLDER, forward slashes
                            ("tests/test_x.py"); group: optional, a name of the group inside the adapter;
                            stdout is strict UTF-8 (invalid bytes are bad list output, never replaced)
  C run FOLDER IDS REPORT   IDS: a file, one ID per line, in the order to run them (as far as the framework can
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
                            Env: ECHO_TEST_TIMEOUT (the bound of the tests in this call: their test_timeouts bound,
                            else test_timeout, seconds); ECHO_TEST_SLOTS: the slots this run
                            borrowed when it split the tests over this folder and them (0: this folder alone),
                            so the adapter shares the machine's cores among the parts.
An adapter with no test yet is fine (`list` prints `[]`). `adapter NAME` bounds both calls: list 15s, the one test
the very-slow limit plus a minute; the whole process tree is killed at the bound (an adapter that starts a build
holds the pipes, so the kill comes first and the reading after) and the timeout is the problem it names.

Owners: a catalog in git, the store tests:owners (_echo/data/tests/owners/): a link record per task, TASK.json
{"task": N, "roots": [ROOT, ...], "areas": [A, ...], "tests": [ID, ...], "created": {ID: COMMIT}, "required":
[ID, ...], "selected": [ID, ...]} (a file is named by its task and says the same; a base that holds no id is left
out; every id of a base must be in `tests`), so tasks in parallel never write the same file, and base.json {"tests":
[ID, ...]}: the tests that were there before the catalog, with no owner. Three bases link a test to a task: `created`
(a hand-in found a new id), `required` (a preparation task gave it: `owners bind`, a repair) and `selected` (the
agent picked it; nothing writes it yet); `tests` is every id linked, the bases' union; a row's author is the task
whose record `created` the id, any record's (a task given a test another made shows that one as its author). A
hand-in tells the point tasks:handed-in (tasks) the task's work context; the tests unit's handler runs the link with
it: the tests the adapters list on the task's branch in no catalog file, in a file the branch's own work changed
since it left its base (--base when given, else --chain's branch, else the latest merge-base with the task's chain
branches - the `chain:<name>` labels name `chain/<name>` -, else the dev branch; a task this clone's store does not
hold says so on stderr, and a store that cannot be read refuses rather than take the chain for none; first-parent
commits, not
what a merge brought in), and not already in that file at the base (its method and, when the id names one, its class
are looked up as words in the file as it was there: a file absent at the base holds no old test, an old unowned test
in a file the task edited is not its; nothing of test code is parsed, so a name only in an old comment reads as old)
are the task's new ones; they go into its file with the creator, the roots of every released chain that held it at
that hand-in (a closed chain's root stays: the chains table, deps and joined keep it, so a closed chain is found
too), its areas and HEAD's commit, which echo commits there; it travels with the branch into dev like any change; a
new record has roots only (no `chain`). The link is written in the work's folder and on its branch only (the context's
`folder` and `branch`: its run's cwd, and the branch a workflow's prepare env named - both must be there): a hand-in
run elsewhere, a run that names no folder, a tree on no branch or on another one is refused and warns, and the
workflow's finish runs the record again in the work's folder (idempotent: a link already made says nothing). A record
from before roots or areas gains them when a hand-in of that task has them; `owners migrate`, run once on the dev
branch after the upgrade, gives every other old record the roots and areas the tasks store knows (a record whose task
the clone's store does not hold is left as it is; `created` cannot be restored: an old test's author stays null). A
hand-in again (the
finish sent the task back) adds the ids the work made since; the commit and the creator already written stay, so a
test's author never moves. Any other id in no catalog file (a record that failed, a branch from before the catalog) is
not this task's: it stays unowned, named in the output (`owners: unowned ...`), until `owners base` takes it: matt-flow
runs it when a chain is merged into dev (on the chain's branch, base.json committed with the merge), so tests other
chains brought into dev stop being unowned. A bound
test is `required`, not `created`: its author stays whoever made it. A renamed test is a new id. Nothing is read from
test code: an adapter only lists an id and its file. `owners` reads the adapters' list to mark catalog ids they no
longer list `(no longer listed)` (`listed: false` in --json); invalid adapter output and a failing adapter fail the
command, and an incomplete listing (an adapter says some tests could not be discovered) is refused: no id is known to
be gone. `owners base` also drops base.json's ids no longer listed when discovery is complete; the link of a hand-in,
`owners record` and `owners` refuse too, while `owners bind` still adds the explicit listed ids it is given. Without
base.json `record` refuses (every test would be new): `owners base` on the dev branch first (matt-flow's next merge
into dev runs it). --task: the tests of each catalog file (not base.json) that changed between
the branch's fork from the dev branch and HEAD (its chain's tasks: on a task's branch off its chain's branch, its own
file and those merged into the chain's branch before it), plus the tests new by the same rule as `record` (the same
base: --base, else the chain branches of the task the run works on - ECHO_TASK_SCOPE -, else dev; the id and its
class not already in the file at the base). Areas and roots are recorded only; no selection reads them. Without
base.json every test is unrecorded, so only the file rule decides: --task is then the tests in the files the branch's
own work changed, the old rule, and says so on stderr each time; `owners base` on the dev branch starts the catalog
(matt-flow's merge into dev runs it too).
The pre-commit point (core:git-pre-commit) lists no adapter when every staged file is one the tests unit ignores (a
doc, echo's own data): no test source is among them.

versions:report: the journal's verdict at the dev and staging heads for `versions status`: green when every test the
last discovery listed passed on that code, red when some failed, stale when a test has no run at it; holds the
release when the dev branch has work to move into staging and its tests are red (failed or over the limit); stale
stays in the card and holds nothing.

Flaky: the journal also keeps flaky.jsonl: one line {"test", "red", "passed", "source", "at"} for each test found red
that then passed at a commit with no change to explain it (`flaky add`; tests-repair makes them from the reds it runs
again at the dev branch's head). It changes nothing a run proved (state, speed, actuality); `list --json` gives each
test's records as `flaky` (the filler's own flaky runs stay in runs.jsonl, `flaky: true`).
"""
import contextlib
import fnmatch
import hashlib
import importlib.util
import io
import json
import math
import os
import random
import re
import shlex
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from echo import api as echo_api
from echo_ext.pr import branches
from echo_ext.problems import problems
from echo_ext.slots import slots
from echo_ext.tasks.store import SCOPE_ENV, Store, TaskError

from . import links, machine_load

API = None  # the tests unit's api: bind() sets it for a command or a handler
ROOT = Path.cwd()  # the worktree the tests are of (api.project.root)
BASE_REF: str | None = None  # --base, a PR's base: where the branch's own changes start; None: the dev branch
CMD = "python _echo/client/echo.py tests"
LIST_TIMEOUT = 15.0  # `adapter`: seconds its `list` gets; the one test gets the very-slow limit plus a minute
BASE = "base"  # owners/base.json: the tests there before the catalog, no owner
FLAKY = "flaky.jsonl"  # in the journal: {"test", "red", "passed", "source", "at"} per line
PERMA = "red.json"  # in the store tests:perma: {ID: {"since": COMMIT, "why": TEXT}}, in git
MARKS = "red.json"  # in the store tests:marks: {ID: {"since": COMMIT, "why": TEXT}}, in git: red on purpose, for now
UNOWNED = "owners: unowned "  # the line of `owners record` naming listed ids in no catalog file that are not the task's
NO_NEW = "owners: no new test on this branch"  # its line when a hand-in adds nothing (not said to an agent)
NO_CATALOG = ("no owner catalog ({}): --task takes the tests in the files the branch changed, the old rule; "
              f"`{CMD} owners base` on the dev branch starts it")  # stderr, each --task
NO_ADAPTERS = ("no test adapters: a unit contributes one to tests:adapters (tests-python, tests-dotnet), a project "
               "its own through its local unit (`python _echo/client/echo.py explain tests:adapters`)")

SPEED = ("fast", "medium", "slow", "very-slow")
RECENT = 5  # a test's speed: the median of its last RECENT load-adjusted times
MEASURED = ("passed", "too-slow")  # results whose seconds measure the test
LIMITS = {"fast": 1.5, "medium": 5.0, "slow": 15.0, "very-slow": 150.0}
PARALLEL_FROM = 30.0  # seconds a run would take before it borrows slots
TOO_SLOW, TIMEOUT = "too-slow", "timeout"
HEADROOM = 4  # a run is too-slow over the next speed's limit, at most this times its own
LOADS = ("cpu", "gpu", "disk")
LEVELS = ("low", "mid", "high")
OK = ("passed", "skipped")
RED = ("failed",)  # a marked test's only result as expected: a timeout proves nothing
GROUPS_KEY = "$groups"  # in an adapter's report: the groups' times
ORDERED_KEY = "$ordered"  # in an adapter's report: true when the tests ran in the order of the ids
GROUP_SHOWN, GROUPS_SHOWN = 1.0, 10  # a run prints the costliest groups, those with this many seconds of preparation
NO_PSUTIL = "tests: psutil is missing"
FASTER = "make test {} faster"
FINISHED = ("passed", "failed", TOO_SLOW)  # a run that finished a test: its actuality on the branch is 1
DECAY, DECAY_CONFLICTS = 0.1, 0.2  # what a merge into the dev branch takes from each test that did not run
FILL_MIN, FILL_GROUP = 3, 0.5  # the filler: at least this many tests; a pick's group mates, this share of the time left
FILLER = "filler at "  # the first line of the filler's section
FASTER_MODEL_TAG = "medium"  # the draft task's model tag (unit tasks)


class TestsError(echo_api.EchoError):
    pass


def bind(api) -> None:
    """The unit's api for the command or handler at hand: its project, settings, stores, points."""
    global API, ROOT, BASE_REF
    API, ROOT, BASE_REF = api, api.project.root, None
    KNOWN.clear()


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

    def __post_init__(self):
        self.speed_tags = frozenset(t for t in self.tags if t in SPEED)
        self.tags = self.tags - self.speed_tags
        self.speed = self.speed or Speed()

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


def settings() -> dict:
    """The unit's settings: limits, load_cap, parallel, ignore, test_deep_performance, test_timeout, test_timeouts
    (unit.json gives the defaults)."""
    return API.settings


def deep() -> bool:
    """Setting `test_deep_performance` (off by default): speeds judge and select tests. Off: a speed is only shown;
    no too-slow, no selection by speed, no draft "make faster", no load accounting."""
    return bool(settings().get("test_deep_performance", False))


def hard_timeout() -> float:
    """Setting `test_timeout`: the seconds one test may take before it is stopped as `timeout` (0: no bound)."""
    return float(settings().get("test_timeout", 300) or 0)


def match_timeout(test_id: str, timeouts: dict[str, float]) -> float | None:
    """The bound `test_id` matches in setting `test_timeouts`: an exact id over a glob, among globs the longest
    pattern; None when no pattern matches (0 is a bound: no bound)."""
    if test_id in timeouts:
        return float(timeouts[test_id])
    patterns = [p for p in timeouts if fnmatch.fnmatchcase(test_id, p)]
    return float(timeouts[max(patterns, key=len)]) if patterns else None


def own_timeout(test_id: str, timeouts: dict[str, float] | None = None) -> float | None:
    """The test's own bound from setting `test_timeouts` (None: no pattern matches); `timeouts` given avoids reading
    the settings (and lets calls without an API fall back to none)."""
    if timeouts is None:
        try:
            timeouts = settings().get("test_timeouts") or {}
        except AttributeError:  # engine.Run called alone in a unit test: no project settings
            return None
    return match_timeout(test_id, timeouts)


def rel(p: Path) -> str:
    """`p` from the repo root when it is inside it, else as it is."""
    try:
        return p.relative_to(ROOT).as_posix()
    except ValueError:
        return p.as_posix()


@dataclass(frozen=True)
class Adapter:
    """A contribution to tests:adapters: the name its tests' ids start with, the command of its unit that lists and
    runs them, the contribution's id."""
    name: str
    unit: str
    command: str
    cid: str

    def argv(self, *args) -> list[str]:
        """`<unit> <command> ARGS` on this set, as a process of its own (killed with its tree on a budget)."""
        return API.command(self.unit, self.command, [str(a) for a in args])


KNOWN: dict[str, Adapter] = {}  # this process's adapters by name: adapters() fills it


def adapters() -> list[Adapter]:
    """One adapter per name, from tests:adapters; a name contributed twice is an error naming both contributions."""
    found: dict[str, Adapter] = {}
    for cid, value in API.point("tests:adapters").values():
        a = Adapter(value["name"], cid.split(":", 1)[0], value["command"], cid)
        if a.name in found:
            raise TestsError(f"adapter {a.name}: {found[a.name].cid} and {a.cid}: one name, one adapter; one of them "
                             "takes another name (its test ids change with it)")
        found[a.name] = a
    KNOWN.clear()
    KNOWN.update(found)
    return [found[k] for k in sorted(found)]


class Discovered(list):
    """The tests discovery lists, and the reasons an adapter's listing was incomplete (a module that failed to
    import): a list, so callers that only run tests keep working; owner marking and pruning refuse on it."""

    def __init__(self, tests=(), incomplete=()):
        super().__init__(tests)
        self.incomplete = list(incomplete)


def inspect_list(text: str, check_files: bool = False) -> tuple[list[dict], list[str], list[str]]:
    """Parse and validate an adapter's `list` stdout: (its test objects, the reasons the listing is incomplete, what
    breaks the contract). The JSON is a list of tests (a complete listing), or {"tests": [TEST, ...], "incomplete":
    WHY} (incomplete: WHY true or a nonblank string, required for that form); a TEST has a nonblank string id and file,
    tags a list of strings and group a string; an id names one test. A test marked `incomplete` (true or WHY) says
    some tests could not be discovered; the test itself stays runnable (a module that failed to import). check_files:
    the files must exist in the repo (the adapter checker; discover only uses the rows)."""
    try:
        printed = json.loads(text)
    except ValueError as e:
        return [], [], [f"stdout is not JSON: {e}"]
    reasons: list[str] = []
    problems: list[str] = []
    if isinstance(printed, dict):
        if not isinstance(printed.get("tests"), list):
            return [], [], ["JSON object with no tests list"]
        raw = printed["tests"]
        reason = printed.get("incomplete")
        if not (reason is True or (isinstance(reason, str) and reason.strip())):
            problems.append('JSON object without an incomplete reason: {"tests": [...], "incomplete": true|WHY}')
        else:
            reasons.append("listing incomplete" if reason is True else reason.strip())
    elif isinstance(printed, list):
        raw = printed
    else:
        return [], [], [f"JSON is {type(printed).__name__}, not a list of tests"]
    items = [it for it in raw if isinstance(it, dict)]
    if len(items) != len(raw):
        problems.append(f"{len(raw) - len(items)} item(s) are not objects")
    ids: list[str] = []
    for i, it in enumerate(raw):
        if not isinstance(it, dict):
            continue
        tid = it.get("id")
        if not isinstance(tid, str) or not tid.strip():
            problems.append(f"item {i} has no id")
            continue
        ids.append(tid)
        f = it.get("file")
        if not isinstance(f, str) or not f.strip():
            problems.append(f"{tid}: no file (the test's file from the repo root)")
        elif Path(f).is_absolute() or f.startswith("/") or "\\" in f or Path(f).as_posix() != f:
            problems.append(f"{tid}: file {f!r} is not repo-relative with forward slashes (e.g. 'tests/test_x.py')")
        elif check_files and not (ROOT / f).exists():
            problems.append(f"{tid}: no such file: {f}")
        if "tags" in it and not (isinstance(it["tags"], list) and all(isinstance(t, str) for t in it["tags"])):
            problems.append(f"{tid}: tags must be a list of strings")
        if "group" in it and not isinstance(it["group"], str):
            problems.append(f"{tid}: group must be a string")
        inc = it.get("incomplete")
        if inc is not None and inc is not False:
            if not (inc is True or (isinstance(inc, str) and inc.strip())):
                problems.append(f"{tid}: incomplete is not true or a nonempty string")
            else:
                reasons.append(f"{tid}: {'incomplete' if inc is True else inc.strip()}")
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        problems.append(f"id {dup} is listed {ids.count(dup)} times; an id names one test")
    return items, reasons, problems


def parse_list(a: Adapter, text: str) -> tuple[list[dict], list[str]]:
    """An adapter's `list` stdout validated for discovery: (the test objects, the reasons the listing is incomplete);
    invalid output is an error before anything is marked or written."""
    items, reasons, problems = inspect_list(text)
    if problems:
        raise TestsError(f"adapter {a.name} ({a.cid}): bad list output: {problems[0]}")
    return items, reasons


def discover() -> list[Test]:
    tests = Discovered()
    reasons: list[str] = []
    for a in adapters():
        r = subprocess.run(a.argv("list", ROOT), cwd=ROOT, capture_output=True, env=API.env())
        if r.returncode != 0:
            detail = (r.stderr or r.stdout)
            if isinstance(detail, bytes):
                detail = detail.decode("utf-8", errors="replace")
            raise TestsError(f"adapter {a.name} ({a.cid}): list failed: {detail.strip()}")
        out = r.stdout
        if isinstance(out, bytes):
            try:
                out = out.decode("utf-8")
            except UnicodeDecodeError as e:
                raise TestsError(f"adapter {a.name} ({a.cid}): bad list output: stdout is not UTF-8: {e}")
        items, why = parse_list(a, out)
        reasons += [f"adapter {a.name}: {w}" for w in why]
        tests += [Test(f"{a.name}:{t['id']}", a.name, t["file"], frozenset(t.get("tags", [])),
                       group=str(t.get("group") or "")) for t in items]
    sizes: dict[str, int] = {}
    for t in tests:
        sizes[t.group_id] = sizes.get(t.group_id, 0) + 1
    for t in tests:
        t.group_size = sizes[t.group_id]
    tests.incomplete = reasons
    return tests


def require_complete_discovery(tests: list[Test]) -> None:
    """Owner commands act on the listed ids: an incomplete listing (a module that failed to import) cannot tell a
    missing test from one not discovered, so refuse before marking or dropping any id."""
    incomplete = getattr(tests, "incomplete", [])
    if incomplete:
        raise TestsError("incomplete test discovery; no id is known to be gone: " + "; ".join(incomplete))


def journal():
    """The clone store of runs, their groups' costs, the tests listed last, the actuality: shared by the worktrees."""
    return API.store("journal")


def owners_dir() -> Path:
    """The owner catalog: the git store tests:owners."""
    return API.store("owners").path


def perma_path() -> Path:
    return API.store("perma").path / PERMA


def marks_path() -> Path:
    return API.store("marks").path / MARKS


def as_expected(result: str, marked: bool) -> bool:
    """A result on HEAD that needs no run and no fix: passed or skipped, or red for a test marked red."""
    return result in RED if marked else result in OK


def ignore_globs() -> list[str]:
    return list(settings()["ignore"])


def ignored(path: str, globs: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, g) for g in globs)


def dirty(globs: list[str]) -> list[str]:
    files = lines_of(git("diff", "--name-only", "HEAD")) + lines_of(git("ls-files", "--others", "--exclude-standard"))
    return [f for f in files if not ignored(f, globs)]


def dev_base() -> str:
    """The dev branch as branches start from it: origin's when the clone has origin."""
    return branches.base(API, fetch_it=False)


def fork_point(base: str | None = None) -> str:
    """Where the current branch left its base (--base, `base`, else the dev branch); empty when unknown."""
    return git("merge-base", BASE_REF or base or dev_base(), "HEAD", check=False)


def chain_base(branches_: list[str]) -> str | None:
    """The commit the branch's chain cut it from: the latest merge-base of HEAD with the chain's branch refs this
    clone has (each branch's local one, and origin's when the clone has origin: either may be the fresher one, a
    stale ref would put the chain's own commits into the branch's work). None when the clone has none of them."""
    origin = branches.has_origin(API)
    best = None
    for chain in branches_:
        refs = [chain] + ([f"origin/{chain}"] if origin else [])
        for ref in refs:
            if not git("rev-parse", "--verify", "--quiet", ref, check=False):
                continue
            mb = git("merge-base", ref, "HEAD", check=False)
            if not mb:
                continue
            # the later of two merge-bases: one that has the other as an ancestor wins
            if best is None or (mb != best and git("merge-base", best, mb, check=False) == best):
                best = mb
    return best


def task_files(base: str | None = None) -> set[str]:
    """The files the branch's own work changed since it left `base`: its first-parent commits, a merge's own diff left
    out (what a merge brought in is another task's work: a test there is not this task's new one)."""
    mb = fork_point(base)
    if not mb:
        return set()
    return set(lines_of(git("log", "--first-parent", "--no-merges", "--name-only", "--format=", f"{mb}..HEAD")))


def is_ancestor(commit: str, of: str) -> bool:
    """True when commit is an ancestor of `of` (or the same commit)."""
    return subprocess.run(["git", "merge-base", "--is-ancestor", commit, of], cwd=ROOT,
                          capture_output=True).returncode == 0


def chain_forks() -> list[str]:
    """Where HEAD forked from a chain branch (local or origin's): merge bases with refs under chain/."""
    refs = lines_of(git("for-each-ref", "--format=%(refname:short)", "refs/heads/chain/", "refs/remotes/origin/chain/",
                        check=False))
    return [mb for ref in refs if (mb := git("merge-base", ref, "HEAD", check=False))]


def mark_forks() -> list[str]:
    """The commits a mark made before this branch's task started is an ancestor of: the base fork and chain forks."""
    return [mb for mb in [fork_point(), *chain_forks()] if mb]


def inherited_mark(entry: dict, forks: list[str]) -> bool:
    """True when the marked test's `since` commit predates this branch's task fork (a mark inherited from the chain)."""
    since = entry.get("since") if isinstance(entry, dict) else None
    return bool(since) and any(is_ancestor(since, fork) for fork in forks)


def chain_records() -> set[str]:
    """The catalog files (their stems, not base.json) the branch brought since it left the dev branch: its chain's
    tasks', on a task's branch also those merged into the chain's branch before it started. Against the dev branch,
    never --base (fork_point): a task's base is its chain's branch, which already holds task 1's file, so that diff
    would drop task 1's tests from task 2."""
    try:
        dev = dev_base()
    except echo_api.EchoError as e:
        dev = BASE_REF  # no dev branch to read: the base it was given
        if not dev:
            raise TestsError(f"--task: {e}")
    mb = git("merge-base", dev, "HEAD", check=False)
    if not mb:
        return set()
    changed = lines_of(git("diff", "--name-only", mb, "HEAD", "--", rel(owners_dir())))
    return {Path(f).stem for f in changed if f.endswith(".json")} - {BASE}


def unrecorded(tests: list[Test], cat: dict[str, dict], base: str | None = None) -> tuple[set[str], list[str]]:
    """The listed ids in no catalog file: (those in a file this branch's own work changed since `base`; the others).
    That is the file's side; whether the id is new is the id's: `existed_at_base` drops those already in their file
    at the base (an old test in a file the task edited)."""
    have, files = owned(cat), task_files(base)
    unowned = {t.id: t.file for t in tests if t.id not in have}
    new = {i for i, f in unowned.items() if f in files}
    return new, sorted(set(unowned) - new)


def test_names(tid: str) -> list[str]:
    """The names a source holds for a test: its last name (the method) and, when its id names one, the class before it
    (`module.Class.method` -> method and Class; `Class.Method` -> Method and Class; `method` -> method). An adapter's
    NAME: prefix is not in the source."""
    parts = tid.split(":", 1)[-1].split(".")
    return [p for p in (parts[-1], parts[-2] if len(parts) > 1 else "") if p]


def word_in(name: str, text: str) -> bool:
    """`name` as a whole word in `text` (letters, digits and _ make a word)."""
    return bool(name) and re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", text) is not None


def existed_at_base(tests: list[Test], ids: set[str], mb: str) -> set[str]:
    """Those of the listed `ids` whose test is already in its file at `mb`, the task's base: the file as it was there
    is read once (`git show`; a file absent at the base holds nothing), and every name of the id - its method and, when
    the id names one, its class - must appear in it as a whole word. Nothing of test code is parsed: a new test that
    reuses a class and a method name of an old one, or a name that only occurs in an old comment or string, reads as
    old (the test stays unowned; `owners base` or a person settles it)."""
    if not ids or not mb:
        return set()
    files = {t.id: t.file for t in tests}
    texts: dict[str, str] = {}
    out = set()
    for tid in sorted(ids):
        path = files.get(tid)
        if not path:
            continue
        if path not in texts:
            texts[path] = git("show", f"{mb}:{path}", check=False)
        text = texts[path]
        if text and all(word_in(name, text) for name in test_names(tid)):
            out.add(tid)
    return out


def task_base() -> str | None:
    """Where `--task`'s own tests start: --base when given (BASE_REF; fork_point takes it first); else the chain
    branches of the task this run works on (`ECHO_TASK_SCOPE`'s work context: the branches its `chain:<name>` labels
    name - a task this clone's store does not hold says so on stderr and falls back to the dev branch); else None (the
    dev branch). TestsError when the store cannot be read at all: the base is not guessed then."""
    if BASE_REF:
        return None
    scope = os.environ.get(SCOPE_ENV, "")
    if not scope.isdigit():
        return None
    context = work_context(int(scope))
    if context is None:
        print(f"tests: --task: task #{scope} is not in this clone's tasks store: its chain branch is unknown, the base "
              "is the dev branch (--base names it)", file=sys.stderr)
        return None
    started = list(context.get("chain_branches") or [])
    return chain_base(started) if started else None


def task_scope(tests: list[Test]) -> tuple[set[str], set[str]]:
    """--task: (the tests of the chain's catalog files and the branch's own new ones not recorded yet; the new ones) -
    new by the same rule as a hand-in's link: a file its own commits changed since its base, the id not already in that
    file at the base. Without base.json the old rule holds: every unowned test in those files."""
    cat = catalog()
    mb = fork_point(task_base())
    new = unrecorded(tests, cat, mb)[0]
    if new and BASE in cat:
        new -= existed_at_base(tests, new, mb)
    return {t for name in chain_records() & set(cat) for t in cat[name]["tests"]} | new, new


def task_tests(tests: list[Test]) -> set[str]:
    """--task: the tests of the chain's catalog files and the branch's new tests not recorded yet."""
    return task_scope(tests)[0]


def task_round_owned(cat: dict[str, dict]) -> set[str]:
    """The test ids owned by this task's round: the catalog files of the task whose branch this is (`task/N`,
    matt-flow's work branch). Another branch (a chain branch during sync, a refresh or release branch) has no
    task-owned marks: a merged task's marked test does not become the chain's."""
    cur = current_task()
    if cur is None:
        return set()
    return {tid for name, rec in cat.items() if name != BASE
            and (name == cur or str(rec.get("task")) == cur) for tid in rec["tests"]}


def left_out_marked(picked: list[Test], new: set[str]) -> tuple[list[Test], list[Test]]:
    """Under --task, a marked test runs only in its owner task's round: on a task branch (`task/N`) its catalog file's
    task, or a new unrecorded test of that branch. Other tasks' rounds and branches with no task round (a chain branch
    during sync) leave every marked test out. -> (picked without them, those left out)."""
    marks = marked_red()
    if not marks:
        return picked, []
    cur = current_task()
    owner = task_round_owned(catalog()) if cur is not None else set()
    allowed = set(owner)
    if cur is not None and new:
        forks = mark_forks()
        inherited = {tid for tid in new if tid in marks and inherited_mark(marks[tid], forks)}
        allowed |= new - inherited
    left = [t for t in picked if t.id in marks and t.id not in allowed]
    if not left:
        return picked, []
    gone = {t.id for t in left}
    return [t for t in picked if t.id not in gone], left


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

    def __init__(self, store, globs: list[str]):
        self.store, self.path = store, store.path / "codes.json"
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
                replace_json(self.store, self.path.name, self.codes)
            except OSError:  # a read-only clone keeps hashing old commits
                pass


def flaky_view(rec: dict) -> dict:
    """One flaky record as the journal and `list --json` show it: {red, passed, source, at}."""
    return {"red": rec.get("red"), "passed": rec["passed"], "source": rec["source"], "at": rec.get("at")}


def flaky_records(path: Path) -> dict[str, list[dict]]:
    """{test: its flaky records, oldest first} from flaky.jsonl; a line that is no record (a torn last line, another
    version's) is skipped, like the runs'."""
    out: dict[str, list[dict]] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and all(isinstance(rec.get(k), str) for k in ("test", "passed", "source")):
            out.setdefault(rec["test"], []).append(rec)
    return out


class Runs:
    """The run journal and what it proves about HEAD."""

    def __init__(self, globs: list[str], store=None):
        self.store = store or journal()
        self.path = self.store.path / "runs.jsonl"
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
        self.actuality = Actuality(self.store)
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                rec = journal_record(line)
                if rec:
                    self.by_test.setdefault(rec["test"], []).append(rec)
        self.by_group = self.read_groups()
        self.flaky = flaky_records(self.store.path / FLAKY)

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

    def bound(self, test_id: str) -> float | None:
        """The applied test_timeouts override of the test's latest run at HEAD (None: no override recorded, e.g. an old
        record or a run without one)."""
        runs = self.by_test.get(test_id, [])
        code = self.head_code() if any("code" in r for r in runs) else None
        for rec in reversed(runs):
            if (rec["code"] == code) if "code" in rec else self.same_code(rec["commit"]):
                b = rec.get("bound")
                return float(b) if isinstance(b, (int, float)) and not isinstance(b, bool) else None
        return None

    def proven(self, test_id: str) -> bool:
        return self.state(test_id) in OK

    def measure(self, tests: list[Test], limits: dict[str, float]) -> list[Test]:
        """The tests with their speed measured from their runs."""
        for t in tests:
            t.speed = measure(self.by_test.get(t.id, []), limits)
        return tests

    def append(self, results: dict[str, dict]) -> None:
        at = time.strftime("%Y-%m-%dT%H:%M:%S")
        code = self.head_code()
        for tid, r in results.items():
            rec = {"test": tid, "commit": self.head, "code": code, "result": r["result"],
                   "seconds": r.get("seconds"), "at": at}
            if "multiplier" in r:
                rec.update(load=r["load"], multiplier=r["multiplier"])
            if r.get("moved"):
                rec.update(moved=r["moved"], speed=r["speed"])
            if r.get("bound") is not None:  # the applied test_timeouts override when the test timed out at it
                rec.update(bound=r["bound"])
            if r.get("shuffled"):  # a filler test run again alone: what it gave in the shuffled order
                rec.update(shuffled=r["shuffled"], **{k: True for k in ("order_dependent", "flaky") if r.get(k)})
            self.store.append(self.path.name, json.dumps(rec))  # a write a line: runs in slots append at once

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
            replace_json(self.store, self.known_path.name, {"commit": self.head, "code": code, "tests": ids})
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
                updated = {**old, "setup": old.get("setup") if c.get("setup") is None else c["setup"]}
                if "setups" in c:
                    updated["setups"] = c["setups"]
                elif c.get("setup") is not None:
                    updated.pop("setups", None)
                c = updated
            kept[c["group"]] = c
        self.by_group = kept
        replace_json(self.store, self.groups_path.name, kept)


def replace_json(store, name: str, data) -> None:
    """The file of the store replaced whole: a reader never sees it torn."""
    store.write(name, json.dumps(data, indent=1))


def number(v) -> float:
    """An actuality read from the file: a number in 0..1, anything else 0."""
    return min(1.0, max(0.0, float(v))) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


class Actuality:
    """Each test's actuality 0..1 per branch, in actuality.json: {BRANCH: {"tests": {ID: N}, "ran": [ID, ...]}}.
    ran: the tests a finished run set on the branch since its last merge. A test the file does not hold is at 0. Every
    change is made under the journal's lock `actuality` and replaces the file whole (runs in other slots of the clone
    change it too)."""

    def __init__(self, store):
        self.store, self.path = store, store.path / "actuality.json"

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
        with self.store.lock(key="actuality", wait=60):
            data = self.read()
            yield data
            replace_json(self.store, self.path.name, data)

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


def current_task() -> str | None:
    """The task whose round this folder is: the N of a `task/N` branch; None elsewhere."""
    branch = current_branch()
    return branch[5:] if branch.startswith("task/") and branch[5:].isdigit() else None


def dev_branch(which: str = "dev") -> str:
    """The project's dev branch (which: or its staging branch), unit pr's setting."""
    return branches.role(API, which)


def unlisted_ids(tests: list[Test], ids: list[str]) -> list[str]:
    """The given ids discovery does not list (order kept)."""
    known = {t.id for t in tests}
    return [i for i in dict.fromkeys(ids) if i not in known]


def require_known(tests: list[Test], ids: list[str]) -> None:
    """Refuse ids discovery does not list (the one message selections, perma/flaky adds and bind share)."""
    unknown = unlisted_ids(tests, ids)
    if unknown:
        raise TestsError(f"no such tests: {', '.join(sorted(unknown))} (`{CMD} list` shows the ids)")


def select(tests: list[Test], tags: list[str], nots: list[str], mine: set[str] | None,
           ids: list[str] | None = None, new_free: bool = False, perma: set[str] = frozenset(),
           own: bool = False) -> list[Test]:
    """mine: only the task's tests (--task: task_tests), None: no such filter. ids None: no id filter; an explicit
    empty list selects nothing. new_free: an unmeasured test has no speed (as the task's own tests), so no speed
    selection hides it. perma: perma red tests, left out unless the task's own or named with --id. own: the named
    ids count as the task's own tests (the preserved merge selection: first run not hidden, measured slow still is)."""
    if ids is not None:
        require_known(tests, ids)
    if not deep():  # speeds select nothing: a speed in --tag / --not / ECHO_TESTS_NOT is left out
        tags, nots, new_free = [x for x in tags if x not in SPEED], [x for x in nots if x not in SPEED], True
    out = []
    for t in tests:
        named = ids is not None and t.id in ids
        eff = t.effective_tags(own=new_free or (own and named) or (mine is not None and t.id in mine))
        if all(x in eff for x in tags) and not any(x in eff for x in nots) and (mine is None or t.id in mine) \
                and (ids is None or named) and (t.id not in perma or t.id in (mine or ()) or named):
            out.append(t)
    return out


def hidden_new(tests: list[Test], chosen: list[Test], tags: list[str], nots: list[str], mine: set[str] | None,
               ids: list[str] | None, perma: set[str] = frozenset(), own: bool = False) -> str:
    """The line for unmeasured tests the selection left out only for counting as very-slow; empty when none."""
    picked = {t.id for t in chosen}
    new = [t for t in select(tests, tags, nots, mine, ids, new_free=True, perma=perma, own=own)  # --id may name measured ones
           if t.speed.name is None and t.id not in picked]
    if not new:
        return ""
    return (f"{len(new)} unmeasured test(s) not selected (very-slow until their first run, e.g. {new[0].id}): "
            f"`{CMD} run --unmeasured` measures them")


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
    """One `run`: its budget (machine_load.Budget: wall seconds by default; with load accounting on, discounted for
    measured CPU load by other processes up to `load_cap`, sampled while the run goes) and the limits; when the
    budget is spent every adapter still running is killed. parallel: the most slots it borrows (None: the setting
    `parallel`); the setting still caps it."""

    def __init__(self, budget: float | None, limits: dict[str, float], cap: float = machine_load.CAP,
                 clock: "machine_load.Budget | None" = None, tick: float = machine_load.TICK,
                 parallel: int | None = None, deep: bool = True, timeout: float = 0.0,
                 timeouts: dict[str, float] | None = None):
        self.budget = budget
        self.limits = limits
        self.cap = cap
        self.parallel = parallel
        self.deep = deep  # setting test_deep_performance: False, a passed test is never too-slow
        self.timeout = timeout  # setting test_timeout: one test's hard bound when it has none of its own (0: none)
        self.timeouts = None if timeouts is None else {str(k): float(v) for k, v in timeouts.items()}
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

    def own_bound(self, test_id: str) -> float | None:
        """The test's own bound from setting `test_timeouts` (None: no pattern matches; 0: no bound)."""
        return own_timeout(test_id, self.timeouts)

    def bound(self, t: Test) -> float:
        """The test's hang bound: its own from setting `test_timeouts` when one matches, else `test_timeout`."""
        own = self.own_bound(t.id)
        return self.timeout if own is None else own

    def start(self, args: list[str], folder: Path, **extra) -> subprocess.Popen | None:
        """An adapter started; None when the budget is spent."""
        with self.lock:
            if self.over.is_set():
                return None
            p = subprocess.Popen(args, cwd=folder, **extra)
            self.procs.add(p)
            return p

    def call(self, folder: Path, adapter: str, tests: list[Test],
             slots: int = 0) -> tuple[dict[str, dict], dict[str, dict]]:
        """The adapter of `folder` on the tests: (the tests' results, the groups' times by group id). Over the budget:
        killed, the tests it did not report time out. slots: the borrowed slots the run is split over (0: solo), so
        the adapter sizes its processes to its share of the cores."""
        got, started, hung = {}, False, False
        bound = self.bound(tests[0]) if tests else self.timeout  # every test of one call has the same bound
        if not self.over.is_set():
            with tempfile.TemporaryDirectory() as d:
                ids, report = Path(d) / "ids.txt", Path(d) / "report.json"
                ids.write_text("".join(t.local_id + "\n" for t in tests), encoding="utf-8")
                extra = {} if os.name == "nt" else {"start_new_session": True}
                env = {**API.env(), TIMEOUT_ENV: f"{bound:g}", SLOTS_ENV: str(slots)}
                p = self.start(KNOWN[adapter].argv("run", folder, ids, report), folder, env=env, **extra)
                if p is not None:
                    started = True
                    try:  # the clock kills it when the budget is spent; the hard bound when the adapter hangs
                        p.wait(timeout=bound * len(tests) + RUN_MARGIN if bound else None)
                    except subprocess.TimeoutExpired:
                        kill_tree(p)
                        hung = True
                    with self.lock:
                        self.procs.discard(p)
                try:
                    got = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}
                except ValueError:
                    got = {}
        if got.pop(ORDERED_KEY, None) is not True:
            self.unordered.add(adapter)
        raw_walls = {}
        for g, w in (got.pop(GROUPS_KEY, None) or {}).items():
            if isinstance(w, dict) and isinstance(w.get("seconds"), (int, float)):
                setup = float(w["setup"]) if isinstance(w.get("setup"), (int, float)) else None
                raw_walls[f"{adapter}:{g}"] = {"wall": float(w["seconds"]), "setup": setup}
        out = {}
        for t in tests:
            r = got.get(t.local_id)
            override = self.own_bound(t.id)
            applied = {"bound": override} if override is not None else {}
            if isinstance(r, dict) and r.get("result") == TIMEOUT:  # the adapter stopped it at its bound
                out[t.id] = {**r, "hard": True, **applied}
                continue
            if hung and not (isinstance(r, dict) and r.get("result") in ("passed", "failed", "skipped")):
                out[t.id] = {"result": TIMEOUT, "hard": True, **applied}  # the adapter itself passed its bound
                continue
            if not (isinstance(r, dict) and r.get("result") in ("passed", "failed", "skipped")):
                res = {"result": TIMEOUT if self.over.is_set() else "missing"}
                if res["result"] == TIMEOUT:
                    res["started"] = started  # False: the adapter never started for this call
                out[t.id] = res
                continue
            out[t.id] = self.judge(t, r)
        walls = {}
        for gid, w in raw_walls.items():
            test_seconds = sum(float(out[t.id]["seconds"]) for t in tests
                               if t.group_id == gid and isinstance(out.get(t.id, {}).get("seconds"), (int, float))
                               and not isinstance(out[t.id]["seconds"], bool))
            call = {"wall": w["wall"], "tests": round(test_seconds, 3), "setup": w["setup"]}
            walls[gid] = {"seconds": w["wall"], "setup": w["setup"],
                          **({"setups": [w["setup"]]} if w["setup"] is not None else {}),
                          "calls": [call]}
        return out, walls

    def judge(self, t: Test, r: dict) -> dict:
        """A passed test over its allowed limit x the load's multiplier is too-slow; over the bare one only: under_load.
        Without a load, bare: no-psutil (the adapter reported null: tried, could not) or no-load (reported none).
        test_deep_performance off: the result as the adapter gave it, never too-slow."""
        if not self.deep:
            return r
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


def batches(tests: list[Test], bound=None) -> list[tuple[str, list[Test]]]:
    """Per adapter: the shared tests in one call per bound (bound(test); None: their own test_timeouts bounds); then
    every exclusive test alone."""
    resolve = bound or (lambda t: own_timeout(t.id))
    shared: dict[tuple[str, float | None], list[Test]] = {}
    alone: list[tuple[str, list[Test]]] = []
    for t in tests:
        if "exclusive" in t.tags:
            alone.append((t.adapter, [t]))
        else:
            shared.setdefault((t.adapter, resolve(t)), []).append(t)
    return [(a, group) for (a, _), group in shared.items()] + alone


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
    """Up to n free prepared slots, detached at HEAD (unit slots; the tag the caller's slots take)."""
    if n < 1:
        return []
    s, head, got = slots.Slots(API), git("rev-parse", "HEAD"), []
    for i in range(n):
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                got.append(slots.borrow(s, f"tests-{os.getpid()}-{i}", head, slots.chosen_tag(None)))
        except echo_api.EchoError:  # no free prepared slot: the run goes on with those it has
            break
    return got


def give_back(folders: list[Path]) -> None:
    if not folders:
        return
    s = slots.Slots(API)
    for f in folders:
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                slots.release(s, int(f.name), force=True)
        except echo_api.EchoError as e:
            print(f"tests: slot {f.name} not given back: {e}", file=sys.stderr)


def call_entries(w: dict) -> list[dict]:
    """The per-call records of a group's wall entry: the adapter's calls (or one record made from the entry)."""
    calls = w.get("calls")
    if isinstance(calls, list) and calls:
        return [dict(c) for c in calls if isinstance(c, dict)]
    return [{"wall": w.get("seconds"), "tests": w.get("tests"), "setup": w.get("setup")}]


def add_walls(into: dict[str, dict], more: dict[str, dict]) -> None:
    """A group run in several calls (an exclusive test or another bound is a call of its own) costs the sum of them;
    setups and calls keep each call's setup and wall/test times so a missing setup can be estimated per call."""
    for g, w in more.items():
        old = into.get(g)
        if old is None:
            into[g] = dict(w)
            if not isinstance(into[g].get("calls"), list) or not into[g].get("calls"):
                into[g]["calls"] = call_entries(w)
            if w.get("setup") is not None and "setups" not in into[g]:
                into[g]["setups"] = [w["setup"]]
            continue
        if not isinstance(old.get("calls"), list) or not old.get("calls"):
            old["calls"] = call_entries({"seconds": old.get("seconds"), "tests": old.get("tests"),
                                         "setup": old.get("setup")})
        old["seconds"] += w["seconds"]
        old["calls"].extend(call_entries(w))
        if w.get("setup") is not None:
            old_setup = old.get("setup")
            old["setup"] = w["setup"] + (old_setup or 0.0)
            setups = old.setdefault("setups", [])
            if not setups and old_setup is not None:
                setups.append(old_setup)
            setups.extend(w["setups"] if isinstance(w.get("setups"), list) else [w["setup"]])


def execute(todo: list[Test], runs: "Runs", run: Run,
            clean: bool) -> tuple[dict[str, dict], dict[str, dict]]:
    """The shared tests split between this folder and borrowed slots, in parallel; then the exclusive ones here.
    Returns the results and the groups' times."""
    shared = [t for t in todo if "exclusive" not in t.tags]
    alone = [t for t in todo if "exclusive" in t.tags]
    cost = lambda g: sum(estimate(t, runs, run.limits) for t in g) + overhead(g[0], runs)  # noqa: E731
    groups = by_group(shared)
    total, longest = sum(map(cost, groups)), max(map(cost, groups), default=0.0)
    setting = int(settings()["parallel"])
    cap = setting if run.parallel is None else min(setting, run.parallel)
    want = cap if clean and total > PARALLEL_FROM else 0
    # a part is worth a slot only while the longest group leaves room for it
    extra = borrow(min(want, len(groups) - 1, math.ceil(total / longest) - 1 if longest else 0))
    slots = len(extra)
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
            for adapter, group in batches(tests, getattr(run, "bound", None)):
                took(run.call(folder, adapter, group, slots=slots))
        threads = [threading.Thread(target=part, args=(f, p))
                   for f, p in zip([ROOT, *extra], split(shared, 1 + len(extra), cost))]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
    finally:
        give_back(extra)
    for adapter, group in batches(alone, getattr(run, "bound", None)):
        took(run.call(ROOT, adapter, group))
    return results, walls


def pick(pool: list[Test], actual: dict[str, float], cost, prep, left: float, rng: random.Random,
         bound=None) -> list[Test]:
    """The filler's tests, in the order picked: the lowest actuality first (ties in random order), then other tests of
    its group, lowest first, while they fit in FILL_GROUP of the time left; the rest of that group is passed over;
    then the next lowest test outside it, and so on while the time lasts. cost(test): its time; prep(test): its
    group's preparation, counted for each call picked (a distinct bound of the group has its own call). Fewer than
    FILL_MIN picked: the next pick is taken whether it fits or not (the window grows for it); group mates over the
    cap make up the minimum only when no other test is left."""
    resolve = bound or (lambda t: None)

    def call_key(t: Test) -> tuple:
        return ("test", t.id, resolve(t)) if "exclusive" in t.tags else ("group", t.group_id, resolve(t))
    order = sorted(pool, key=lambda t: (actual.get(t.id, 0.0), rng.random()))
    picked, seen, calls = [], set(), set()
    for first in order:
        if first.id in seen:
            continue
        seen.add(first.id)
        need = cost(first) + prep(first)
        if need > left and len(picked) >= FILL_MIN:
            continue
        picked.append(first)
        calls.add(call_key(first))
        left -= need
        room = FILL_GROUP * max(left, 0.0)
        for t in order:
            if t.group_id != first.group_id or t.id in seen:
                continue
            seen.add(t.id)
            key = call_key(t)
            extra = prep(t) if key not in calls else 0.0
            if cost(t) + extra <= room:
                picked.append(t)
                calls.add(key)
                room -= cost(t) + extra
                left -= cost(t) + extra
    taken = {t.id for t in picked}
    picked += [t for t in order if t.id not in taken][:max(0, FILL_MIN - len(picked))]
    return picked


def filler_pool(tests: list[Test], chosen: list[Test], perma: set[str] = frozenset(),
                by_speed: bool = True) -> list[Test]:
    """What the filler picks from: the tests not selected, classified, not perma red; by_speed (setting
    test_deep_performance on) also measured and not very-slow."""
    ids = {t.id for t in chosen} | set(perma)
    return [t for t in tests if t.id not in ids and not t.problems()
            and (not by_speed or t.speed.name not in (None, SPEED[-1]))]


def fill(pool: list[Test], runs: "Runs", run: Run, rng: random.Random) -> Run | None:
    """The filler: after the selected tests, the time `run` has left goes to tests of `pool` by pick(), in a shuffled
    order. Recorded like any run; prints its section (FILLER); never changes the exit code. Its window (None: no
    test to fill with)."""
    dev = dev_branch()
    cost = lambda t: estimate(t, runs, run.limits)  # noqa: E731
    bound = getattr(run, "bound", None)
    if bound is None:
        timeouts, default = settings().get("test_timeouts") or {}, hard_timeout()

        def bound(t: Test) -> float:
            own = match_timeout(t.id, timeouts)
            return default if own is None else own
    prep = lambda t: per_call_setup(runs.by_group.get(t.group_id))  # noqa: E731
    if run.clock is not None:  # the report after the selected tests is the run's time too, as is the pick below
        run.clock.tick()
    left = run.left() or 0.0
    picked = pick(pool, runs.actuality.of(dev), cost, prep, left, rng, bound)
    if not picked:
        print(f"{FILLER}{runs.head}: no test to fill with")
        return None
    need = sum(map(cost, picked)) + sum(prep(g[0]) * group_calls(g, bound) for g in by_group(picked))
    if run.clock is not None:
        run.clock.tick()
        left = run.left() or 0.0
        run.clock.grow(max(0.0, need - left))  # the verdict names it: "of Bs + Gs for the filler"
    window = Run(max(left, need), run.limits, run.cap, parallel=run.parallel, deep=run.deep, timeout=run.timeout,
                 timeouts=getattr(run, "timeouts", None))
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
    if run.deep:
        report_moved(settle(picked, runs, run.limits, results), runs, changed=[])
    keep_run(runs, picked, results, costs)
    for line in filler_lines(runs.head, [t.id for t in picked], results):
        print(line)
    return window


def confirmed(first: dict, again: dict | None, ordered: bool) -> dict:
    """A filler test's result in the shuffled window (failed or too-slow) and its run alone (None: the window had
    ended, or the run's budget killed it) -> the result to keep. The run alone counts; a solo run stopped at its own
    bound is kept with that result and its bound. A too-slow nothing confirmed alone is dropped like a killed test (a
    moment of load is no finding); a failure stays a failure, with no verdict on the order. Failed and then passed
    alone: order-dependent when the adapter kept the shuffled order, else flaky."""
    if again is None or (again["result"] == TIMEOUT and not again.get("hard")):
        return {"result": TIMEOUT, "unconfirmed": TOO_SLOW} if first["result"] == TOO_SLOW else first
    if again["result"] == TIMEOUT:  # the run alone hit its own bound: it counts, with its bound
        return {**again, "shuffled": first["result"]}
    verdict = {"order_dependent" if ordered else "flaky": True} if first["result"] == "failed" and again[
        "result"] in OK else {}
    return {**again, "shuffled": first["result"], **verdict}


def filler_lines(head: str, ids: list[str], results: dict[str, dict]) -> list[str]:
    """The filler's section: `filler at COMMIT: counts (never red)`, then a line per test to fix. A test stopped at
    its own bound ran and is recorded (not a budget kill): its line names the bound when the run recorded one."""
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
        elif r["result"] == TIMEOUT and r.get("hard"):
            bound = r.get("bound")
            lines.append(f"  timeout: {tid}" + (f" (its bound {bound:g} s)" if isinstance(bound, (int, float))
                                                 and not isinstance(bound, bool) else ""))
    unconfirmed = sum(results[tid].get("unconfirmed") == TOO_SLOW for tid in ids)
    hard = sum(results[tid]["result"] == TIMEOUT and bool(results[tid].get("hard")) for tid in ids)
    killed = sum(results[tid]["result"] == TIMEOUT for tid in ids) - unconfirmed - hard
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
        wall_seconds, tests_seconds = float(w["seconds"]), sum(r["seconds"] for r in rs)
        cost = {"group": g, "wall": round(wall_seconds, 3), "tests": round(tests_seconds, 3),
                "count": len(ts), "setup": None if w.get("setup") is None else round(w["setup"], 3)}
        calls = w.get("calls")
        per_call = []
        if isinstance(calls, list) and calls:
            n = len(calls)
            avg_tests, avg_wall = tests_seconds / n, wall_seconds / n
            for c in calls:
                if not isinstance(c, dict):
                    continue
                setup = c.get("setup")
                if isinstance(setup, (int, float)) and not isinstance(setup, bool):
                    per_call.append(float(setup))
                    continue
                wall = c.get("wall")
                if not isinstance(wall, (int, float)) or isinstance(wall, bool):
                    wall = avg_wall
                call_tests = c.get("tests")
                if not isinstance(call_tests, (int, float)) or isinstance(call_tests, bool):
                    call_tests = avg_tests
                per_call.append(max(0.0, float(wall) - float(call_tests)))  # a missing setup: wall beyond tests
        elif isinstance(w.get("setups"), list):
            per_call = [float(x) for x in w["setups"] if isinstance(x, (int, float)) and not isinstance(x, bool)]
        if per_call:
            cost["setups"] = [round(x, 3) for x in per_call]
        costs.append(cost)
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


def flaky_of(runs: "Runs", test_id: str) -> list[dict]:
    """The test's flaky records as `list --json` shows them: {red, passed, source, at}, oldest first."""
    return [flaky_view(r) for r in runs.flaky.get(test_id, [])]


def cmd_list(tests: list[Test], runs: Runs, as_json: bool = False, branch: str | None = None) -> int:
    """branch: whose actuality is shown (default: the dev branch)."""
    branch = branch or dev_branch()
    actual = runs.actuality.of(branch)
    timeouts = settings().get("test_timeouts") or {}
    if as_json:
        rows = []
        for t in tests:
            row = {"id": t.id, "file": t.file, "tags": sorted(t.tags), "group": t.group_id,
                   "group_size": t.group_size, "setup": round(overhead(t, runs), 3),
                   "speed": t.speed.name, "median": t.speed.median,
                   "measured": t.speed.runs,
                   "state": runs.state(t.id), "runs": len(runs.by_test.get(t.id, [])),
                   "last": last_run(runs.by_test.get(t.id, [])), "flaky": flaky_of(runs, t.id),
                   "problems": t.lint(),
                   "actuality": actual.get(t.id, 0.0), "branch": branch}
            own = own_timeout(t.id, timeouts)
            if own is not None:
                row["bound"] = own
            rows.append(row)
        print(json.dumps(rows))
        return 0
    for t in tests:
        n = len(runs.by_test.get(t.id, []))
        problems = t.lint()  # once per test: it sorts and joins
        mark = f"  UNCLASSIFIED: {'; '.join(problems)}" if problems else ""
        group = f"group {t.group}  " if t.group else ""
        flaky = len(runs.flaky.get(t.id, []))
        seen = f", flaky {flaky}x" if flaky else ""
        own = own_timeout(t.id, timeouts)
        bound = f", its bound {own:g} s" if own is not None else ""
        print(f"{t.id}  {t.speed.text()}  [{' '.join(sorted(t.tags))}]  {group}{runs.state(t.id)}, "
              f"{n} run{'s' * (n != 1)}, actuality {actual.get(t.id, 0.0):g} on {branch}{bound}{seen}{mark}")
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


def faster_task(t: Test, before: Speed, after: Speed, commit: str) -> str:
    """A draft task to make the moved test faster (unit tasks), unless one with its title is not finished yet:
    what was done. Under the journal's lock `faster`: runs in several slots of one clone see the same move."""
    env = {k: v for k, v in API.env().items() if k != SCOPE_ENV}  # echo makes it, outside any agent's chain

    def tasks(*args: str):
        r = API.run("tasks", args[0], [*args[1:], "--json"], capture_output=True, text=True, encoding="utf-8",
                    errors="replace", env=env)
        if r.returncode != 0:
            raise TestsError(f"tasks {args[0]}: {(r.stderr or r.stdout).strip()}")
        return json.loads(r.stdout)

    title = FASTER.format(t.id)
    try:
        with journal().lock(key="faster", wait=60):
            same = [x for x in tasks("list") if x["title"] == title and x["status"] not in ("done", "dropped")]
            if same:
                return f"task #{same[0]['id']} is already there"
            made = tasks("add", title, "--model-tag", FASTER_MODEL_TAG, "--label", "tests", "--body",
                         faster_body(t, before, after, commit))
            return f"draft task #{made['id']}: {title}"
    except (echo_api.EchoError, ValueError, KeyError) as e:
        return f"no task made: {e}"


def faster_body(t: Test, before: Speed, after: Speed, commit: str) -> str:
    return (f"Test {t.id} ({t.file}) moved from {before.name} to {after.name} at commit {commit}: the median of its "
            f"last {after.runs} load-adjusted times is {after.median:.2f}s, over the {before.name} limit. Make the "
            "test (or the code it runs) faster so that it is back in its speed; never move a test to a slower speed "
            f"by hand (speeds are measured, `{CMD} list` shows them).")


def report_moved(moved: list[tuple], runs: Runs, changed: list[str]) -> None:
    for t, before, after in moved:
        made = ("; no draft task: this run is not recorded (uncommitted changes), the draft comes with the recorded run"
                if changed else "; " + faster_task(t, before, after, runs.head))
        if made.startswith("; no task made"):  # the move is recorded: no later run sees it again
            made += (f"; the move is recorded, so add the task yourself: `python _echo/client/echo.py tasks add "
                     f"\"{FASTER.format(t.id)}\" --model-tag {FASTER_MODEL_TAG} --label tests`")
        print(f"slower: {t.id} moved from {before.name} to {after.text()}{made}")


def keep_run(runs: Runs, tests: list[Test], results: dict[str, dict], costs: list[dict]) -> None:
    """A run on committed code recorded: its results but the ones killed by the budget, its groups' costs, and the
    finished tests' actuality on the current branch."""
    runs.append({tid: r for tid, r in results.items() if r["result"] != TIMEOUT or r.get("hard")})
    runs.keep_groups(costs, {t.group_id: t.group_size for t in tests})
    runs.actuality.finished(current_branch(), [tid for tid, r in results.items()
                                               if r["result"] in FINISHED or r.get("hard")])


def write_report(path: str | Path | None, results: dict[str, dict]) -> None:
    """The selected tests' final outcomes in JSON ({ID: {result, seconds, cached, listed}}), when --report names a
    file: cached outcomes say `cached`, discovery misses say `listed: false`."""
    if not path:
        return
    data = {}
    for tid, r in results.items():
        entry = {"result": r["result"]}
        if isinstance(r.get("seconds"), (int, float)):
            entry["seconds"] = r["seconds"]
        if r.get("cached"):
            entry["cached"] = True
        if r.get("listed") is False:
            entry["listed"] = False
        if r["result"] == TIMEOUT and "started" in r:
            entry["started"] = bool(r["started"])
        if r.get("bound") is not None:
            entry["bound"] = r["bound"]
        data[tid] = entry
    Path(path).write_text(json.dumps(data), encoding="utf-8")


AUTO = "auto"  # run --budget auto: sized by the tests the run takes
TIMEOUT_ENV = "ECHO_TEST_TIMEOUT"  # the adapter's env: the bound of the tests in this call, seconds (0: none)
SLOTS_ENV = "ECHO_TEST_SLOTS"  # the adapter's env: the borrowed slots a split run shares the cores over (0: solo)
RUN_MARGIN = 60.0  # seconds an auto budget has beyond the tests' bounds and preparation: adapters' start, discovery


def group_calls(tests: list[Test], bound) -> int:
    """The adapter calls batches() makes for one group's tests: one per distinct bound of its shared tests, and one
    for each exclusive test."""
    shared = {bound(t) for t in tests if "exclusive" not in t.tags}
    return len(shared) + sum("exclusive" in t.tags for t in tests)


def per_call_setup(c: dict | None) -> float:
    """What one call of the group costs to prepare: the largest of its recorded per-call setups, else its recorded
    preparation (0: unknown)."""
    if not c:
        return 0.0
    setups = c.get("setups")
    if isinstance(setups, list):
        vals = [float(x) for x in setups if isinstance(x, (int, float)) and not isinstance(x, bool)]
        if vals:
            return max(vals)
    return preparation(c)


def sized(tests: list[Test], runs: "Runs", limits: dict[str, float]) -> float:
    """An auto budget: each test's too-slow bound (a new test: very-slow's limit; deep performance off: its own bound
    when test_timeouts gives it one), each group's preparation once per call and RUN_MARGIN, so only a run past all of
    them is killed."""
    timeouts, default = settings().get("test_timeouts") or {}, hard_timeout()

    def call_bound(t: Test) -> float:
        own = match_timeout(t.id, timeouts)
        return default if own is None else own

    if deep():
        bound = lambda t: t.allowed(limits)  # noqa: E731
    else:
        bound = lambda t: call_bound(t) or t.limit(limits)  # noqa: E731
    setup = sum(per_call_setup(runs.by_group.get(g[0].group_id)) * group_calls(g, call_bound)
                for g in by_group(tests))
    return round(sum(map(bound, tests)) + setup + RUN_MARGIN, 1)


def cmd_run(tests: list[Test], runs: Runs, force: bool, budget: float | str | None = None,
            pool: list[Test] | None = None, rng: random.Random | None = None, parallel: int | None = None,
            missing_ids: list[str] | tuple[str, ...] = (), report: str | Path | None = None) -> int:
    """budget: seconds, AUTO (sized() of the tests it runs) or None. pool: the tests the filler picks from (--fill),
    None: no filler. parallel: the most slots it borrows (--parallel), None: the setting; the smaller of the two is
    used. missing_ids: the ids discovery did not list (--allow-missing);
    they are results `missing` in the report and the exit code, never run. The report carries every selected test:
    cached ones explicitly, then the run's final outcomes after settle and the journal write."""
    if pool is not None and report is not None:
        raise TestsError("--report cannot be combined with --fill: the filler's tests are not the selection")
    if importlib.util.find_spec("psutil") is not None:
        close(NO_PSUTIL)  # psutil is importable again: an open "psutil is missing" problem is stale
    bad = unclassified(tests)
    if bad:
        raise TestsError("tests without classification; tag them first:\n  " + "\n  ".join(bad))
    marks = marked_red()
    todo = [t for t in tests if force or not as_expected(runs.state(t.id), t.id in marks)]
    todo_ids = {t.id for t in todo}
    cached = {} if force else {t.id: {"result": runs.state(t.id), "cached": True}
                               for t in tests if t.id not in todo_ids}
    if len(todo) < len(tests):
        as_marked = sum(t.id in marks for t in tests if t.id not in todo_ids)
        print(f"{len(tests) - len(todo)} test(s) already passed on this code"
              + (f" ({as_marked} of them red as marked)" if as_marked else "") + "; not run again (--force runs them)")
    if not todo and pool is None and not missing_ids:
        write_report(report, cached)
        return 0
    changed = dirty(runs.globs)
    cfg = settings()
    if budget == AUTO:
        budget = sized(todo, runs, limits_of(cfg))
        print(f"budget auto: {budget:g}s, the {len(todo)} test(s)' too-slow bounds, their groups' preparation and "
              f"{RUN_MARGIN:g}s")
    on = deep()
    run = Run(budget, limits_of(cfg), float(cfg["load_cap"]) if on else 1.0, parallel=parallel, deep=on,
              timeout=hard_timeout(), timeouts=cfg.get("test_timeouts") or {})
    try:
        if todo or missing_ids:
            code = run_selected(todo, runs, run, changed, verdict=pool is None, missing_ids=missing_ids,
                                cached=cached, report=report if pool is None else None)
        else:
            code = 0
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


def run_selected(todo: list[Test], runs: Runs, run: Run, changed: list[str], verdict: bool = True,
                 missing_ids: list[str] | tuple[str, ...] = (), cached: dict[str, dict] | None = None,
                 report: str | Path | None = None) -> int:
    """The selected tests run, reported and recorded: the exit code. verdict: the budget's line ends the report
    (False: the caller prints it after the filler). missing_ids: ids discovery did not list, reported missing with
    `listed: false`; cached: already proven outcomes, reported with `cached: true`. The report is written last, after
    settle and the journal write succeeded."""
    executed, walls = execute(todo, runs, run, clean=not changed)
    results = {tid: {"result": "missing", "listed": False} for tid in missing_ids}
    results.update(cached or {})
    results.update(executed)
    run.finish()
    moved = settle(todo, runs, run.limits, results) if run.deep else []
    marks = marked_red()
    bad = {tid: r for tid, r in results.items() if not as_expected(r["result"], tid in marks)}
    for tid, r in results.items():
        if r.get("under_load") and not r.get("moved"):
            print(f"passed only under load: {tid}{why_slow(r)}")
    report_moved(moved, runs, changed)
    for tid, r in results.items():
        if tid in marks and tid not in bad:
            print(f"red as marked: {tid} ({r['result']}; {marks[tid].get('why') or 'no reason given'})")
    for tid, r in bad.items():
        if tid in marks and r["result"] in OK:
            print(f"failed: {tid} (marked red, but it {r['result']}: make it catch what it is for, or take the mark "
                  f"off: `{CMD} red clear {tid}`)")
            continue
        own = run.own_bound(tid) if r["result"] == TIMEOUT and r.get("hard") else None
        if tid in marks and r["result"] == TIMEOUT and r.get("hard"):
            if own:
                print(f"timeout: {tid} (its bound {own:g} s; marked red but timed out: it proves nothing; make it fail "
                      f"within its bound {own:g} s)")
            else:
                print(f"timeout: {tid} (marked red but timed out: it proves nothing; make it fail within test_timeout)")
            continue
        suffix = " (marked red)" if tid in marks else ""
        if r["result"] == TIMEOUT and not r.get("hard"):  # the run's budget, not the test's bound
            suffix = (" (the run's budget ran out before it started" if r.get("started") is False
                      else " (the run's budget killed it") + ("; marked red)" if tid in marks else ")")
        elif own:
            suffix = f" (its bound {own:g} s)" + ("; marked red" if tid in marks else "")
        print(f"{r['result']}: {tid}{why_slow(r) if r['result'] == TOO_SLOW else ''}{suffix}")
    if any(r["result"] == TOO_SLOW for r in bad.values()):
        print("note: too-slow is over the limit of the speed after the test's measured one. One run over it can be "
              "noise (the speed did not move): run it again. When it stays over, make the test (or the code it "
              "runs) faster; its speed is measured from its runs, never set by a tag")
    print(f"{len(results) - len(bad)} passed or skipped, {len(bad)} failed or not run")
    costs = group_costs(results, todo, walls)
    if run.deep:
        print_costs(costs)
    for line in unscaled(todo, results) if run.cap > 1 else ():  # load accounting off: nothing was to be scaled
        print(line)
    if run.over.is_set():
        print(f"over budget: the run spent its {run.budget:g}s of budget and was killed")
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
        keep_run(runs, todo, executed, costs)
    write_report(report, results)
    return 3 if run.over.is_set() else 1 if bad else 0


def limits_of(cfg: dict) -> dict[str, float]:
    return {**LIMITS, **(cfg.get("limits") or {})}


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
                f"load (`{sys.executable} -m pip install psutil` installs it)")
        record(NO_PSUTIL, text)
        out.append(f"limits unscaled for {len(bare)} test(s): {text[len('tests: '):]}")
    return out


def record(prefix: str, text: str) -> None:
    """A record in `problems`, once while one with the same prefix is open."""
    if not any((p.get("text") or "").startswith(prefix) for p in problems.items(API)):
        problems.add(API, text, source="tests", echo=True, kind=prefix)


def close(prefix: str) -> None:
    """Close every open problem whose text starts with `prefix` (the cause went away: psutil is importable again)."""
    ids = [p["id"] for p in problems.items(API) if (p.get("text") or "").startswith(prefix)]
    if ids:
        problems.close(API, ids)


EXCUSED_ENV = "ECHO_TESTS_EXCUSED"  # check: tests a pipeline judged red before the branch's change (see `check`)


def excused() -> tuple[dict[str, str], str]:
    """ECHO_TESTS_EXCUSED for this HEAD and fork point: ({ID: why}, ""), or ({}, why it counts for nothing); none
    set: ({}, "")."""
    raw = os.environ.get(EXCUSED_ENV, "").strip()
    if not raw:
        return {}, ""
    try:
        given = json.loads(raw)
        head, start, ids = given["head"], given["start"], given["tests"]
        if not (isinstance(head, str) and isinstance(start, str) and isinstance(ids, dict)
                and all(isinstance(k, str) and isinstance(v, str) for k, v in ids.items())):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return {}, f"{EXCUSED_ENV} is not {{\"head\": SHA, \"start\": SHA, \"tests\": {{ID: WHY}}}}: ignored"
    here, fork = git("rev-parse", "HEAD", check=False), fork_point()
    if here != head or fork != start:
        return {}, (f"{EXCUSED_ENV} ignored: it is for HEAD {head[:10]} left at {start[:10]}, this is HEAD "
                    f"{here[:10]} left at {fork[:10] or 'unknown'}")
    return ids, ""


def cmd_check(tests: list[Test], runs: Runs, argv: list[str]) -> int:
    errors = unclassified(tests)
    if errors:
        errors = ["tests without classification; tag them:"] + [f"  {e}" for e in errors]
    marks = marked_red()
    excuse, ignored = excused()
    bad = [t for t in tests if not as_expected(runs.state(t.id), t.id in marks)]
    let = [t for t in bad if t.id in excuse]
    if let:  # not red: shown so the PR's reviewer sees what this branch leaves red, and why
        shown = []
        for t in let:
            state = runs.state(t.id)
            own = runs.bound(t.id) if state == TIMEOUT else None
            bound = f" (its bound {own:g} s)" if own is not None else ""
            shown.append(f"  {t.id}: {state}{bound}; {excuse[t.id]}")
        print("\n".join(["tests red before this branch's change, not its own (excused):"] + shown))
    pending = []
    for t in bad:
        if t.id in excuse:
            continue
        state = runs.state(t.id)
        own = runs.bound(t.id) if state == TIMEOUT else None
        if t.id in marks and state == TIMEOUT:
            bound = f"its bound {own:g} s" if own is not None else "test_timeout"
            pending.append(f"  {t.id}: timeout (marked red but timed out: it proves nothing; make it fail within "
                           f"{bound})")
        else:
            bound = f" (its bound {own:g} s)" if own is not None else ""
            pending.append(f"  {t.id}: {state}{bound}" + (", but marked red" if t.id in marks else ""))
    if pending and ignored:
        errors.append(ignored)
    if pending:
        cmd = shlex.join(["python", "_echo/client/echo.py", "tests", "run", *argv])
        errors += ["tests not passed on this commit:"] + pending + [
            f"run `{cmd}`; for each failure find out whether the code or the test is wrong and fix that cause "
            "(never loosen or skip a test to make it pass), commit"]
    moved = moved_here(tests, runs) if deep() else []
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


def bounded(cmd: list[str], timeout: float) -> tuple[int, str, str] | None:
    """`cmd` from the repo root with its whole process tree killed at `timeout`. None: no answer in time. The pipes
    are read after the kill: a child the adapter started (dotnet's MSBuild, VBCSCompiler) holds them, and waiting for
    the read first is no bound at all."""
    extra = {} if os.name == "nt" else {"start_new_session": True}
    p = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         encoding="utf-8", errors="replace", env=API.env(), **extra)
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
    """`adapter NAME`: the adapter answers its contract (`list` and `run`); says what is wrong."""
    known = adapters()
    found = [a for a in known if a.name == name]
    if not found:
        print(f"tests: no adapter {name} in tests:adapters (there: {', '.join(a.name for a in known) or 'none'})",
              file=sys.stderr)
        return 1
    a = found[0]
    problems: list[str] = []
    items: list[dict] = []
    reasons: list[str] = []
    listed = bounded(a.argv("list", ROOT), LIST_TIMEOUT)
    if listed is None:
        problems.append(f"list: no answer in {LIST_TIMEOUT:g}s (a list that waits on stdin, on a lock or on a build?)")
    elif listed[0] != 0:
        problems.append(f"list: exit {listed[0]}: {(listed[2] or listed[1]).strip()}")
    else:
        items, reasons, found = inspect_list(listed[1], check_files=True)
        problems += [f"list: {p}" for p in found]
    ids = [it["id"] for it in items if isinstance(it.get("id"), str) and it["id"].strip()]
    ran = ""
    if items and ids:
        problems += check_run(a, ids[0])
        ran = f", run {ids[0]}"
    if problems:
        for p in problems:
            print(f"adapter {name} ({a.cid}): {p}", file=sys.stderr)
        return 1
    incomplete = f", incomplete: {'; '.join(reasons)}" if reasons else ""
    print(f"adapter {name} ({a.cid}): list {len(ids)} test(s){incomplete}{ran}: the contract holds")
    return 0


def check_run(a: Adapter, tid: str) -> list[str]:
    """`run` of one test: writes REPORT in the contract's format; what is wrong with it."""
    bound = check_bound()
    with tempfile.TemporaryDirectory() as d:
        ids, report = Path(d) / "ids.txt", Path(d) / "report.json"
        ids.write_text(tid + "\n", encoding="utf-8")
        got = bounded(a.argv("run", ROOT, ids, report), bound)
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
    lasting = {dev_branch(), dev_branch("staging")}
    decay = (DECAY_CONFLICTS if conflicts else DECAY) if into == dev_branch() and not no_decay else 0.0
    handed, decayed = Actuality(journal()).merged(branch, into, decay, keep=branch in lasting)
    print(f"actuality: {branch} merged into {into}: {handed} test(s) run on it handed in, at the higher of the two"
          + (f"; {decayed} test(s) that did not run on {branch} lost {decay:g}" if decay else
             " (no decay: " + ("--no-decay" if no_decay else "not the dev branch") + ")"))
    return 0


def ref_of(name: str) -> str | None:
    """origin's branch when the clone has one (what the team sees), else the local branch; None without either."""
    return branches.ref(API, name)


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


def report() -> list[dict]:
    """versions:report: the tests at the dev and staging heads, and what holds the release (red only: stale stays in
    the card, it does not hold)."""
    globs = ignore_globs()
    runs = Runs(globs)
    codes = CodeCache(runs.store, globs)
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
    return reports


def catalog() -> dict[str, dict]:
    """The owner catalog: {file stem: its record} (base.json as BASE), a link record each (`links`). A file that is no
    record is an error naming it (conflict markers a merge left, a hand edit): the catalog is read whole or not at
    all."""
    out = {}
    for p in sorted(owners_dir().glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
        except ValueError as e:
            raise TestsError(f"{rel(p)}: not JSON ({e}); fix the file, the owner catalog is read whole")
        said = links.problem(data, p.stem, BASE)
        if said:
            raise TestsError(f"{rel(p)}: {said}; fix the file, the owner catalog is read whole")
        out[p.stem] = data
    return out


def owned(cat: dict[str, dict]) -> set[str]:
    """Every test id in a catalog file: base.json's too."""
    return {t for rec in cat.values() for t in rec["tests"]}


def write_owners(name: str, data: dict) -> Path:
    path = owners_dir() / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="\n")
    return path


def parse_perma(text: str, where: str, what: str = "perma red") -> dict[str, dict]:
    """A perma red (or red marks) map from its JSON text (a BOM is allowed; every value is an object): {id: {"since",
    "why"}}."""
    try:
        data = json.loads(text.lstrip("\ufeff"))
    except ValueError as e:
        raise TestsError(f"{where}: not JSON ({e}); fix the file")
    if not (isinstance(data, dict) and all(isinstance(v, dict) for v in data.values())):
        raise TestsError(f"{where}: no {what} map ({{ID: {{\"since\", \"why\"}}}}); fix the file")
    return data


def _read_map(path: Path, what: str) -> dict[str, dict]:
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise TestsError(f"{rel(path)}: {e}")
    return parse_perma(text, rel(path), what)


def perma_red() -> dict[str, dict]:
    """The perma red tests: {id: {"since", "why"}}; none without the file. A file that is no such map is an error."""
    return _read_map(perma_path(), "perma red")


def marked_red() -> dict[str, dict]:
    """The tests marked red on purpose: {id: {"since", "why"}}; none without the file."""
    return _read_map(marks_path(), "red marks")


def committed(paths: list[Path], message: str) -> None:
    """These files of git stores committed on the current branch, with their stores' format stamps, nothing else."""
    files = sorted({rel(p) for p in paths} | {rel(p.parent / ".format") for p in paths})
    git("add", "--", *files)
    git("commit", "-q", "-m", message, "--", *files)


def write_perma(data: dict[str, dict], path: Path | None = None) -> Path:
    path = path or perma_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(sorted(data.items())), indent=1) + "\n", encoding="utf-8", newline="\n")
    return path


def cmd_perma(tests: list[Test] | None, action: str | None, ids: list[str], why: str | None, as_json: bool) -> int:
    """The perma red tests: list them, mark (add) or unmark (clear) ids. Not committed."""
    data = perma_red()
    if action == "add":
        unknown = set(ids) - {t.id for t in tests}
        if unknown:
            raise TestsError(f"no such tests: {', '.join(sorted(unknown))} (`{CMD} list` shows the ids)")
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


def cmd_red(tests: list[Test] | None, action: str | None, ids: list[str], why: str | None, as_json: bool) -> int:
    """The tests marked red on purpose: list them, mark (add) or unmark (clear) ids. Not committed."""
    data, path = marked_red(), marks_path()
    if action == "add":
        unknown = set(ids) - {t.id for t in tests}
        if unknown:
            raise TestsError(f"no such tests: {', '.join(sorted(unknown))} (`{CMD} list` shows the ids)")
        since = git("rev-parse", "HEAD", check=False)
        write_perma({**data, **{i: {"since": since, "why": why} for i in ids}}, path)
        print(f"marked red: {len(ids)} test(s) in {rel(path)}; commit it. A run expects them red now")
        return 0
    if action == "clear":
        left = {i: v for i, v in data.items() if i not in ids}
        if left or path.exists():
            write_perma(left, path)
        print(f"marked red: {len(set(ids) & set(data))} test(s) cleared in {rel(path)}; commit it")
        return 0
    files = {t.id: t.file for t in tests or []}
    rows = [{"id": i, "file": files.get(i), "since": v.get("since"), "why": v.get("why")} for i, v in sorted(data.items())]
    if as_json:
        print(json.dumps(rows))
        return 0
    for r in rows:
        print(f"{r['id']}  {r['file'] or '(not listed)'}  since {(r['since'] or '-')[:10]}  {r['why'] or ''}")
    print(f"{len(rows)} test{'s' * (len(rows) != 1)} marked red")
    return 0


def cmd_flaky(tests: list[Test] | None, ids: list[str], passed: str | None, red: str | None, source: str | None,
              as_json: bool) -> int:
    """The flaky tests: list them, or record ids as flaky (`add`: ids given). Only the journal changes; an add holds
    the journal's `flaky` lock from its deduplication read to its append, so two identical adds make one record."""
    if not ids:
        known = flaky_records(journal().path / FLAKY)
        rows = [{"id": i, "records": [flaky_view(r) for r in recs]} for i, recs in sorted(known.items())]
        if as_json:
            print(json.dumps(rows))
            return 0
        for row in rows:
            last = row["records"][-1]
            print(f"{row['id']}  {len(row['records'])}x  last: " + (f"red at {last['red'][:10]}, " if last["red"] else "")
                  + f"passed at {last['passed'][:10]}  {last['source']}")
        print(f"{len(rows)} flaky test{'s' * (len(rows) != 1)}")
        return 0
    require_known(tests, ids)
    commits = {}
    for what, value in (("passed", passed), ("red", red)):
        if value is None:
            continue
        sha = git("rev-parse", "--verify", "--quiet", f"{value}^{{commit}}", check=False)
        if not sha:
            raise TestsError(f"--{what}: no such commit: {value}")
        commits[what] = sha
    at = time.strftime("%Y-%m-%dT%H:%M:%S")
    made = 0
    store = journal()
    with store.lock(key="flaky", wait=60):
        known = flaky_records(store.path / FLAKY)
        for i in dict.fromkeys(ids):
            rec = {"test": i, "red": commits.get("red"), "passed": commits["passed"], "source": source, "at": at}
            if any((r.get("red"), r["passed"], r["source"]) == (rec["red"], rec["passed"], source)
                   for r in known.get(i, [])):
                continue  # the same finding again (a task run twice): once
            store.append(FLAKY, json.dumps(rec))
            known.setdefault(i, []).append(rec)
            made += 1
    print(f"flaky: {made} of {len(set(ids))} test(s) recorded in the journal"
          + (f", {len(set(ids)) - made} were there" if made != len(set(ids)) else ""))
    return 0


def cmd_owners_bind(tests: list[Test], task: int, chain: str | None, ids: list[str]) -> int:
    """These listed tests are the task's to run from its start: into its file as `required`, committed on the current
    branch. They are no `created` ones (the task did not make them: their author stays), so binding rewrites no
    one's."""
    unknown = set(ids) - {t.id for t in tests}
    if unknown:
        raise TestsError(f"no such tests: {', '.join(sorted(unknown))} (`{CMD} list` shows the ids)")
    old = catalog().get(str(task), {})
    have = set(old.get("tests", []))
    if set(ids) <= have:
        print(f"owners: the {len(ids)} test(s) are #{task}'s already")
        return 0
    path = write_owners(str(task), links.bound(old, task, ids, chain))
    committed([path], f"#{task} tests: bound {len(set(ids) - have)} test(s)")
    print(f"owners: {len(set(ids) - have)} test(s) bound to #{task} in {rel(path)}, committed")
    return 0


def work_context(task: int) -> dict | None:
    """The task's work context as tasks reads it (its areas, the roots of every released chain that holds it, the
    branches its `chain:<name>` labels name, where the work is). None: this clone's store reads but holds no such task
    (a record written for one it never had). TestsError: the store cannot be read at all - the task's chain would be
    unknown then and is never taken for none."""
    try:
        store = Store(API.of("tasks"))
    except (echo_api.EchoError, OSError, ValueError, sqlite3.Error) as e:
        raise TestsError(f"the tasks store cannot be read: {e}") from None
    try:
        if not store.knows(task):
            return None
        return store.work_context(task)
    except (TaskError, echo_api.EchoError, OSError, ValueError, sqlite3.Error) as e:
        raise TestsError(f"the tasks store cannot be read: {e}") from None
    finally:
        store.close()


def cmd_owners(tests: list[Test], task: int | None, chain: str | None, areas: list[str], as_json: bool,
               roots=()) -> int:
    """Each test's link as the catalog holds it, marked when adapters no longer list the id; a filter (all of them
    together) leaves base.json's tests out: they have no owner. `chain` reads the branch of a record from before roots;
    when the catalog holds records with roots, a note on stderr says what reads them (JSON or text alike)."""
    require_complete_discovery(tests)
    listed = {t.id for t in tests}
    cat = catalog()
    rows = [{**r, "listed": r["id"] in listed} for r in links.rows(cat, BASE, task, roots, chain, areas)]
    if chain and any(links.roots_of(rec) for name, rec in cat.items() if name != BASE):
        print(f"tests: --chain reads records from before roots by their branch; records with roots are read by "
              f"`{CMD} owners --root ROOT` (the task the chain was released with)", file=sys.stderr)
    if as_json:
        print(json.dumps([{k: v for k, v in r.items() if k != "listed" or not v} for r in rows]))
        return 0
    if not (owners_dir() / f"{BASE}.json").exists():
        print(f"no owner catalog in {rel(owners_dir())}/ yet: `{CMD} owners base` starts it", file=sys.stderr)
    for r in rows:
        print(links.line(r) + ("" if r["listed"] else "  (no longer listed)"))
    print(f"{len(rows)} test{'s' * (len(rows) != 1)}")
    return 0


def cmd_owners_base(tests: list[Test]) -> int:
    """Every listed test in no catalog file into base.json: no owner; base.json ids no adapter lists any more leave it.
    Not committed: matt-flow's merge into dev runs it on the chain's branch and commits base.json with the merge; by
    hand when the catalog ships."""
    require_complete_discovery(tests)
    cat = catalog()
    listed = {t.id for t in tests}
    new = listed - owned(cat)
    base = cat.get(BASE, {}).get("tests", [])
    gone = set(base) - listed
    if not new and not gone:
        print("owners: every listed test is in the catalog already")
        return 0
    path = write_owners(BASE, {**cat.get(BASE, {}), "tests": sorted((set(base) - gone) | new)})
    what = ([f"{len(new)} test(s) into {rel(path)} (no owner)"] if new else [])
    what += [f"{len(gone)} test(s) no longer listed out of {rel(path)}"] if gone else []
    print(f"owners: {'; '.join(what)}; commit it")
    return 0


def cmd_owners_migrate() -> int:
    """Records from before roots get the roots of every released chain the tasks store says their task was in (closed
    ones too) and the task's areas; `created` stays out (who made an old test is not known: its author stays unknown)
    and a file from before roots keeps its `chain`. A record whose task this clone's store does not hold is left as it
    is (named); one already holding `roots` is not touched again. Not committed: run on the dev branch once after the
    upgrade (`owners --root` reads the migrated roots). TestsError when the store cannot be read."""
    cat = catalog()
    migrated, left = [], []
    for stem, rec in sorted(cat.items()):
        if stem == BASE or "roots" in rec:
            continue
        task = rec.get("task")
        context = work_context(task) if isinstance(task, int) else None
        if context is None:
            left.append(stem)
            continue
        fixed = links.record(task, rec["tests"], rec.get("created"), rec.get("required") or [],
                             rec.get("selected") or [], set(rec.get("areas") or []) | set(context.get("areas") or []),
                             context.get("roots") or [], rec.get("chain"))
        if fixed != rec:
            write_owners(stem, fixed)
            migrated.append(stem)
    if migrated:
        print(f"owners: {len(migrated)} record(s) got their roots and areas in {rel(owners_dir())}/; commit it: "
              + ", ".join(migrated))
    else:
        print("owners: nothing to migrate")
    if left:
        print(f"owners: {len(left)} record(s) left as they are (their task is not in this clone's tasks store): "
              + ", ".join(left))
    return 0


def link_owners(tests: list[Test], task: int, context: dict | None = None, areas=(), chain: str | None = None) -> dict:
    """The task's link after this call (a hand-in's, or `owners record`): the tests in no catalog file whose file the
    branch's own work changed since it left the task's base, and that were not already in that file at the base, are
    the task's new ones (`created` at HEAD's commit); its file gains the roots of every released chain that holds it
    (closed ones too: the link outlives the chain) and its areas. The base is --base when given (nothing else is
    consulted), else `chain`'s branch, else the latest merge-base of HEAD with the task's chain branches (the
    branches its `chain:<name>` labels name, a task's branch being cut from its chain's), else the dev branch; one
    commit, `mb`, is computed once and every rule below measures from it, and a task this clone's store does not hold
    says so on stderr. `context`: the task's work context (the hand-in, `tasks`' `handed-in` point, gives what tasks
    told it); None: read it - a person's call; a store that cannot be read refuses (TestsError) rather than take the
    chain for none. Ids in the task's file no longer listed leave it and its bases; the task's tests, and those
    deleted, leave perma red (the branch carries that into the dev branch only with its merge). Returns {"new", "gone",
    "cleared", "unowned", "roots", "areas", "written"}: sorted ids, the roots and areas the record gained, whether
    anything was committed."""
    require_complete_discovery(tests)
    cat = catalog()
    if BASE not in cat:
        raise TestsError(f"no {rel(owners_dir())}/{BASE}.json: every test would be new; run `{CMD} owners base` on "
                         "the dev branch and commit it first (matt-flow does when a chain is merged into dev)")
    context = work_context(task) if context is None else context
    if context is None:  # this clone's store holds no such task: its chain is unknown, never taken for none
        print(f"tests: task #{task} is not in this clone's tasks store: its chain is unknown, the base is the dev "
              "branch (--base or --chain names it)", file=sys.stderr)
        context = {}
    if BASE_REF:  # --base is the base: no chain branch is consulted
        mb = fork_point()
    else:  # --chain names the base; else the branches the task's `chain:<name>` labels name; else the dev branch
        started = [chain] if chain else list(context.get("chain_branches") or [])
        mb = fork_point(chain_base(started) if started else None)
    if not mb:
        raise TestsError("no base to compare the branch with (--base, the task's chain branch or the dev branch): "
                         "without it no new test can be told from an unowned one")
    roots = list(context.get("roots") or [])
    areas = [*areas, *(context.get("areas") or [])]
    new, others = unrecorded(tests, cat, mb)
    if new:
        old_ids = existed_at_base(tests, new, mb)
        new -= old_ids
        others = sorted(set(others) | old_ids)
    old = cat.get(str(task), {})
    gone = set(old.get("tests", [])) - {t.id for t in tests}  # the task deleted them
    roots_added, areas_added = sorted(set(roots) - set(old.get("roots") or [])), sorted(
        set(areas) - set(old.get("areas") or []))
    paths, what = [], []
    if new or gone or roots_added or areas_added:
        paths.append(write_owners(str(task), links.created(old, task, {t.id for t in tests}, new,
                                                           git("rev-parse", "HEAD"), areas, roots)))
    mine = (set(old.get("tests", [])) | new) - gone
    perma = perma_red()
    cleared = sorted((mine | gone) & set(perma))
    if cleared:
        paths.append(write_perma({i: v for i, v in perma.items() if i not in cleared}))
    if new:
        what.append(f"owner of {len(new)} new test(s)")
    if gone:
        what.append(f"{len(gone)} deleted test(s) out")
    if cleared:
        what.append(f"{len(cleared)} test(s) out of perma red")
    if not what:  # only the link's attributes grew: the record is rewritten for them
        if roots_added:
            what.append("roots " + ", ".join(map(str, roots_added)))
        if areas_added:
            what.append("areas " + ", ".join(areas_added))
    if paths:
        committed(paths, f"#{task} tests: " + "; ".join(what))
    return {"new": sorted(new), "gone": sorted(gone), "cleared": cleared, "unowned": sorted(others),
            "roots": roots_added, "areas": areas_added, "written": bool(paths)}


def cmd_owners_record(tests: list[Test], task: int, chain: str | None = None, areas=(), context: dict | None = None,
                      ) -> int:
    """The task's link, written into its file and committed on the current branch (`link_owners` says which tests
    are new and what the base is). Other ids in no catalog file stay unowned and are named."""
    got = link_owners(tests, task, context, areas, chain)
    own = f"{rel(owners_dir())}/{task}.json"
    if not got["written"]:
        print(NO_NEW)
    else:
        if got["new"]:
            print(f"owners: {len(got['new'])} new test(s) of #{task} in {own}, committed: " + ", ".join(got["new"]))
        if got["gone"]:
            print(f"owners: {len(got['gone'])} deleted test(s) out of {own}, committed: " + ", ".join(got["gone"]))
        if got["cleared"]:
            print(f"owners: {len(got['cleared'])} test(s) of #{task} out of perma red, committed: "
                  + ", ".join(got["cleared"]))
        if got["roots"]:
            print(f"owners: #{task} in chain root(s) {', '.join(map(str, got['roots']))} in {own}, committed")
        if got["areas"]:
            print(f"owners: #{task} areas {', '.join(got['areas'])} in {own}, committed")
    if got["unowned"]:
        print(f"{UNOWNED}{len(got['unowned'])} test(s) not #{task}'s (in no catalog file, and not new since its base: "
              f"not in a file its own work changed, or already there): {', '.join(got['unowned'])}; "
              f"`{CMD} owners base` on the dev branch (or matt-flow's next merge into dev) gives them to "
              f"{BASE}.json")
    return 0


def same_folder(a, b) -> bool:
    """Whether two paths are the same folder of this machine (Windows names compare without case)."""
    return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))


def record_hand_in(context: dict) -> None:
    """`tasks:handed-in`: the task's work context says who made the tests this hand-in found, the roots of the
    released chains that hold it, its areas, the branches it is cut from and where the work was (`folder`, `branch`);
    the owner catalog keeps the link (the branch echoes it into). The context must name both: a hand-in whose run names
    no work folder, whose tree is on no branch (a detached HEAD) or on another one, or that runs in a folder other than
    the work's (the main checkout, another slot) says so and writes nothing - the finish's retry records it in the
    work's folder. What was linked or left unowned is said in the agent's output; a hand-in that changed nothing says
    nothing. A set with no test adapter, or a project without the catalog (no base.json: nothing tells a new test from
    an old one), has nothing to link."""
    tid = int(context["id"])
    if not (owners_dir() / f"{BASE}.json").is_file():
        return
    folder = context.get("folder")
    if not isinstance(folder, str) or not folder or not same_folder(folder, ROOT):
        raise TestsError(f"the hand-in ran in {ROOT}, not in the work folder its run started in "
                         f"({folder or 'not named'}): nothing is written (it would go to another branch)")
    branch = context.get("branch")
    at = git("rev-parse", "--abbrev-ref", "HEAD", check=False)
    if not isinstance(branch, str) or not branch or at != branch:
        raise TestsError(f"the hand-in's tree is on {at or 'no branch (detached HEAD)'}, the task's work branch is "
                         f"{branch or 'not named'}: nothing is written")
    tests = discover()
    if not tests:
        return
    got = link_owners(tests, tid, context)
    said = []
    if got["new"]:
        said.append(f"tests: {len(got['new'])} new test(s) of #{tid} linked to it (committed): " + ", ".join(got["new"]))
    if got["gone"]:
        said.append(f"tests: {len(got['gone'])} deleted test(s) removed from #{tid} (committed): "
                    + ", ".join(got["gone"]))
    if got["roots"]:
        said.append(f"tests: #{tid} linked to chain root(s) {', '.join(map(str, got['roots']))} (committed)")
    if got["areas"]:
        said.append(f"tests: #{tid} linked to areas {', '.join(got['areas'])} (committed)")
    if got["unowned"]:
        said.append(f"tests: {len(got['unowned'])} test(s) in no catalog file and not new for #{tid} stay unowned "
                    f"(not your work; the hand-in stands): " + ", ".join(got["unowned"]))
    for line in said:
        print(line)


def staged_ignored_only() -> bool:
    """Every staged file is one the tests unit ignores (a doc, echo's own data): no test source among them, so a
    pre-commit has nothing to list the adapters for."""
    files = lines_of(git("diff", "--cached", "--name-only"))
    return all(ignored(f, ignore_globs()) for f in files)


@dataclass
class Chosen:
    """The tests a command works on: `tests` the selection, `everything` all measured (the filler's pool), their
    journal, the perma red ids, and the given ids discovery did not list (only with allow_missing)."""
    tests: list[Test]
    everything: list[Test]
    runs: Runs
    perma: set[str]
    missing: list[str] = field(default_factory=list)


def resolve_ids(tests: list[Test], ids: list[str], allow_missing: bool = False) -> tuple[list[str], list[str]]:
    """The given ids discovery lists and the ones it does not; ordinary selections refuse an unknown id."""
    missing = unlisted_ids(tests, ids)
    if missing and not allow_missing:
        require_known(tests, ids)
    absent = set(missing)
    return [i for i in dict.fromkeys(ids) if i not in absent], missing


def chosen(cmd: str, tags: list[str], nots: list[str], task: bool, ids: list[str] | None, unmeasured: bool,
           allow_missing: bool = False, own: bool = False, no_marked: bool = False) -> Chosen:
    """The selection of list, groups, run and check: tags, --not (and ECHO_TESTS_NOT), --task, --id (None: no id
    filter; an explicit empty selection selects nothing; --allow-missing: ids discovery does not list are left out and
    returned as missing), --unmeasured, --own (named ids count as the task's own tests for speed selection),
    --no-marked (every test marked red is left out, even one named with --id). A new test a selection hides is said,
    never silent: a fresh clone would otherwise select nothing and pass."""
    tests = discover()
    if not KNOWN:
        print(NO_ADAPTERS, file=sys.stderr)
    never = [t for t in os.environ.get("ECHO_TESTS_NOT", "").split(",") if t.strip()]
    nots = list(nots) + never
    runs = Runs(ignore_globs())
    runs.keep_known([t.id for t in tests])
    tests = everything = runs.measure(tests, limits_of(settings()))
    known_ids, missing = resolve_ids(tests, ids or [], allow_missing)  # against discovery, before --unmeasured
    if unmeasured:  # each once, with the very-slow limit, whatever a speed selection says
        tests = [t for t in tests if t.speed.name is None]
    base = owners_dir() / f"{BASE}.json"
    if task and not base.exists():  # the fallback is the old rule: never silent
        print(NO_CATALOG.format(rel(base)), file=sys.stderr)
    mine, new = task_scope(tests) if task else (None, set())
    perma = set(perma_red())
    present = {t.id for t in tests}
    wanted = None if ids is None else [i for i in known_ids if i in present]
    picked = select(tests, tags, nots, mine, wanted, new_free=unmeasured, perma=perma, own=own)
    hidden = "" if unmeasured else hidden_new(tests, picked, tags, nots, mine, wanted, perma, own=own)
    if no_marked:
        marks = marked_red()
        picked = [t for t in picked if t.id not in marks]
    if task:
        picked, left = left_out_marked(picked, new)
        if left:
            line = (f"{len(left)} marked test(s) left out of this task's round: another task owns them, they run in "
                    "their own round (the marks come off at the chain end)")
            print(line, file=sys.stderr if cmd in ("list", "groups") else sys.stdout)
    if hidden:
        print(hidden, file=sys.stderr if cmd == "list" else sys.stdout)
    return Chosen(picked, everything, runs, perma, missing)
