*

## tests
tag tests with the framework's categories (C#: [Category("exclusive")]); never a speed: speed is measured
tags: load (cpu-|gpu-|disk- low|mid|high), perf, exclusive (runs alone), staging (must pass before staging)
too-slow: make the test or the code faster; never move it to a slower speed
group: tests sharing preparation (class, fixture); a new test joins the group with the same setup
cleanup: a test cleans up after itself; never depends on order or leftovers
list: `python _echo/echo.py run tests list`; help: `run tests --help`

## code
new or changed tests need tags (never a speed)
