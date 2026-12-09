*

## tests
tests: tag each test w/ framework categories (C#: [Category("fast")])
speed: exactly one of fast|medium|slow|very-slow = per-test time limit 1.5s|5s|15s|150s; over it -> fails too-slow
load: optional; cpu-|gpu-|disk- low|mid|high (none = low)
perf: proves performance
exclusive: runs alone
run: python _echo/echo.py run tests run [--tag T] [--not T] [--task] [--id ID] [--budget S]; same-code passed tests !rerun
budget: run over S seconds -> killed, exit 3; long runs borrow free slots in parallel by themselves
run list: python _echo/echo.py run tests list; shows group/tags/state/runs
group: tests sharing preparation (class, fixture) = 1 group; parallel run gives whole groups to parts, never splits one; adapter reports it, none = test is its own group; exclusive runs alone, outside its group
group cost: after run costliest groups printed: wall vs sum of tests' times + setup (fixtures once per group; python adapter only); only all-passed groups; `run tests groups [SELECT] [--all]` shows last
new test: put into existing group w/ same preparation (same class/fixture), !new class repeating setup
cleanup: test cleans up after itself (files, processes, state); group's tests must not depend on order or leftovers
help: run tests --help

## code
tests: new/changed need tags
pr open: run `python _echo/echo.py run tests run --task` on committed code first; refused until task tests pass
