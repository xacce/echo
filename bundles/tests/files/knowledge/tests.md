*

## tests
tests: tag each test w/ framework categories (C#: [Category("fast")])
speed: exactly one of fast|medium|slow|very-slow = per-test time limit 1.5s|5s|15s|150s; over it -> fails too-slow
under load: limit x min(5, 1/(1-u)), u = CPU|disk busy share by others while the test ran (psutil, adapter reports it per test; CPU only when cores >=90% used); runs.jsonl keeps load+multiplier
load: optional; cpu-|gpu-|disk- low|mid|high (none = low)
perf: proves performance
exclusive: runs alone
run: python _echo/echo.py run tests run [--tag T] [--not T] [--task] [--id ID] [--budget S]; same-code passed tests !rerun
budget: run over S seconds -> killed, exit 3; long runs borrow free slots in parallel by themselves
run list: python _echo/echo.py run tests list; shows tags/state/runs
help: run tests --help

## code
tests: new/changed need tags
pr open: run `python _echo/echo.py run tests run --task` on committed code first; refused until task tests pass
