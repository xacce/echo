*

## tests
tests: tag each test w/ framework categories (C#: [Category("fast")])
speed: exactly one of fast|medium|slow|very-slow = per-test time limit 1.5s|5s|15s|150s; over it -> fails too-slow
load: optional; cpu-|gpu-|disk- low|mid|high (none = low)
perf: proves performance
exclusive: runs alone
group: tests prepared together (a unittest class, an NUnit/xUnit fixture) are one group; a parallel run never splits one; a new test goes into the group whose preparation it uses; tests clean up after themselves
group cost: printed after a run, wall time against the sum of its tests' times (1.0x = no preparation of its own; adapter reports no wall time -> no line); expensive -> move tests apart or make the preparation cheaper
run: python _echo/echo.py run tests run [--tag T] [--not T] [--task] [--id ID] [--budget S]; same-code passed tests !rerun
budget: run over S seconds -> killed, exit 3; long runs borrow free slots in parallel by themselves
run list: python _echo/echo.py run tests list; shows tags/group/state/runs
help: run tests --help

## code
tests: new/changed need tags
pr open: run `python _echo/echo.py run tests run --task` on committed code first; refused until task tests pass
