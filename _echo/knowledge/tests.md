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
run: python _echo/echo.py run tests run [--tag T] [--not T] [--task] [--id ID] [--budget S]; same-code passed tests !rerun
budget: run over S seconds -> killed, exit 3; long runs borrow free slots in parallel by themselves
run list: python _echo/echo.py run tests list; shows measured speed + median/tags/state/runs
help: run tests --help

## code
tests: new/changed need tags (load, exclusive, ...; never speed)
pr open: run `python _echo/echo.py run tests run --task` on committed code first; refused until task tests pass
