*

## tests
tests: tag each test w/ framework categories (C#: [Category("fast")])
speed: exactly one of fast|slow|very-slow
load: optional; cpu-|gpu-|disk- low|mid|high (none = low)
perf: proves performance
exclusive: runs alone
run: python _echo/echo.py run tests run [--tag T] [--not T] [--task]; same-code passed tests !rerun
run list: python _echo/echo.py run tests list; shows tags/state/runs
help: run tests --help

## code
tests: new/changed need tags
pr open: run `python _echo/echo.py run tests run --task` on committed code first; refused until task tests pass
