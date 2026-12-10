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
exclusive: its group runs in the exclusive pass, after the parallel parts (alone, not in a shared part)
group: tests prepared together (a unittest class, an NUnit/xUnit fixture) are one group; a parallel run never splits one (an exclusive member takes the whole group to the exclusive pass); a new test goes into the group whose preparation it uses; tests clean up after themselves
group cost: printed after a run: wall time and the sum of its tests' times, ratio only when the tests took >=0.5s (interpreter startup is not "preparation"); runs.jsonl keeps a group record (adapter, group, wall, sum) -> the next split weighs a group by max(sum, last wall); wall times share the run's load, compare within one quiet run; adapter reports no wall time -> no line
run: python _echo/echo.py run tests run [--tag T] [--not T] [--task] [--id ID] [--budget S] [--fill] [--seed N] [--branch B]; same-code passed tests !rerun; prints `actuality set on BRANCH`
actuality: 0..1 per test per branch (actuality.json next to runs.jsonl); recorded finished run (passed|failed|too-slow|skipped) -> 1 on current branch; killed, uncommitted, detached HEAD (no --branch) -> no change
merged: python _echo/echo.py run tests merged BRANCH --into INTO [--conflicts]; the merger calls it (squash = no ancestry), in the clone where BRANCH's tests ran; INTO = max per test; into dev only: each test not run in BRANCH -0.1 (-0.2 conflicts), floor 0; same merge again (same INTO + tip) = no change
fill: run --fill (needs --budget) fills time left after selection, only on clean tree after green pass in budget: lowest actuality on dev first, its group up to 50% of time left, then next group; never very-slow/unmeasured/--not; min 3 (window grows); shuffled (--seed N repeats)
filler outcomes !change exit code; filler records !prove, !fail check; failed -> draft `fix test ID`, order-dependent -> draft `test ID leaks state`, with commit; lines `filler failed|missing|order-dependent: ID at COMMIT; draft task #N: TITLE[ (already open)]` or `; no draft task (WHY): ...`, `filler too-slow: ID at COMMIT (...)`; killed by window = not recorded
budget: run over S seconds -> killed, exit 3; long runs borrow free slots in parallel by themselves
run list: python _echo/echo.py run tests list [--json] [--branch B]; shows measured speed + median/tags/group/state/runs (filler apart)/actuality on B (default dev) and the last run (`last AT (RESULT) at COMMIT`)
last run: `RESULT, filler` when it was a filler; a filler run is real for its time/actuality but proves nothing for state, so last_result + last_filler say why state can still be never/stale
--json keys: id/file/tags/group/speed/median/measured/state/runs/filler_runs/actuality/last_run/last_commit/last_result/last_filler/problems
help: run tests --help

## code
tests: new/changed need tags (load, exclusive, ...; never speed)
pr open: run `python _echo/echo.py run tests run --task` on committed code first; refused until task tests pass
