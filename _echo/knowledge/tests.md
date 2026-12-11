*

## tests
tag tests with the framework's categories (C#: [Category("exclusive")]); never a speed: speed is measured
tags: load (cpu-|gpu-|disk- low|mid|high), perf, exclusive (runs alone), staging (must pass before staging)
too-slow: make the test or the code faster; never move it to a slower speed
group: tests sharing preparation (class, fixture); a new test joins the group with the same setup
cleanup: a test cleans up after itself; never depends on order or leftovers
list: `python _echo/echo.py run tests list`; help: `run tests --help`
adapter: echo's own in `_echo/scripts/test-adapters/` (only a bundle writes there), the project's own in `echo-adapters/` (`tests.adapters`; `_name.py` is a helper); `list` gives each test its id and a repo-relative file, `run` writes the report; `run tests adapter check NAME` proves both, bounded (15s / very-slow+60s, tree killed)

## code
new or changed tests need tags (never a speed)
