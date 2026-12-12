*

## tests
tag tests with the framework's categories (C#: [Category("exclusive")]); never a speed: speed is measured
tags: load (cpu-|gpu-|disk- low|mid|high), perf, exclusive (runs alone), staging (must pass before staging)
too-slow: make the test or the code faster; never move it to a slower speed
group: tests sharing preparation (class, fixture); a new test joins the group with the same setup
cleanup: a test cleans up after itself; never depends on order or leftovers
list: `python _echo/client/echo.py tests list`; help: `tests list --help`
adapter: a unit's contribution to tests:adapters (`explain tests:adapters`), the project's own in its local unit; `list FOLDER` gives each test its id and a repo-relative file, `run FOLDER IDS REPORT` writes the report; `tests adapter NAME` proves both, bounded (15s / very-slow+60s, tree killed)

## code
new or changed tests need tags (never a speed)
