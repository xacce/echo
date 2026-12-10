*

## tests
tests: tag each test w/ framework categories (C#: [Category("exclusive")])
speed: measured, !tagged: median of last 5 load-adjusted times (runs.jsonl, local to the clone) -> fast|medium|slow|very-slow = limit 1.5s|5s|15s|150s; 1 outlier !moves it
new test (no run): first run w/ 150s; selects as very-slow except as the task's own test (--task); `run --unmeasured` measures all new ones (fresh clone)
!set speed tag (lint refuses); `--tag fast` / `--not very-slow` select by measured speed
too-slow (over the NEXT speed's limit, max 4x own: slow -> 60s): 1 run = maybe noise -> run again; stays over -> make test/code faster, !move it; median moves slower -> no red, echo makes draft task "make test X faster", `check` lists it
under load: limit x min(5, 1/(1-u)), u = CPU|disk busy share by others while the test ran (psutil, adapter reports it per test); runs.jsonl keeps load+multiplier
load: optional; cpu-|gpu-|disk- low|mid|high (none = low)
perf: proves performance
exclusive: runs alone
staging: must pass before dev goes into staging; release runs it at any speed (very-slow too)
run: python _echo/echo.py run tests run [--tag T] [--not T] [--task] [--id ID] [--budget S]; same-code passed tests !rerun
budget: run over S seconds -> killed, exit 3; long runs borrow free slots in parallel by themselves
run list: python _echo/echo.py run tests list [--branch B]; shows measured speed + median/group/tags/state/runs/actuality (default: on dev); `--json` adds group (NAME:GROUP, own id when none) + group_size and the last run in the journal (result, commit, time; any branch of the clone; Studio's tests tab reads it)
actuality: 0..1 per test + branch (actuality.json next to runs.jsonl, local to the clone); recorded run that finished it (passed|failed|too-slow) -> 1 on current branch; killed/skipped/not recorded -> unchanged
status: `echo status` (trigger `scripts/tests.py status`): dev and staging heads green|red|stale from the journal; holds the release when dev has work to move and its tests are stale or red; the last `run tests list|run|check` writes the discovered ids to tests.json, so a removed test stops counting
merge: after merging run `python _echo/echo.py run tests merged BRANCH --into B [--conflicts]`; B = max over tests run on BRANCH; into dev only: other tests -0.1 (conflicts -0.2), floor 0 (`--no-decay`: none, for a run on a side branch that merged no code); BRANCH's record dropped after (!dev/staging); unknown BRANCH refused
filler: `run ... --budget S --fill`: time left -> lowest actuality on dev, its group mates (<=50% of time left), next...; >=3 tests (window grows past the budget); !very-slow; shuffled; failed/too-slow rerun alone, that result recorded (too-slow !confirmed alone -> !recorded); outcomes !exit code: section from line `filler at COMMIT:` lists failed/order-dependent/flaky/too-slow -> draft tasks w/ commit
group: tests sharing preparation (class, fixture) = 1 group; parallel run gives whole groups to parts, never splits one; adapter reports it, none = test is its own group; exclusive runs alone, outside its group
group cost: after run costliest groups printed: wall vs sum of tests' times + setup (fixtures once per group; python adapter only); only all-passed groups; `run tests groups [SELECT] [--all]` shows last
new test: put into existing group w/ same preparation (same class/fixture), !new class repeating setup
cleanup: test cleans up after itself (files, processes, state); group's tests must not depend on order or leftovers
help: run tests --help

## code
tests: new/changed need tags (load, exclusive, ...; never speed)
pr open: run `python _echo/echo.py run tests run --task` on committed code first; refused until task tests pass
