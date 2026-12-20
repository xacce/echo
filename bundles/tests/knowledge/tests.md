*

## tests
tag tests with the framework's categories (C#: [Category("exclusive")]); never a speed: speed is measured
tags: load (cpu-|gpu-|disk- low|mid|high), perf, exclusive (runs alone), staging (must pass before staging)
too-slow: make the test or the code faster; never move it to a slower speed
group: tests sharing preparation (class, fixture); a new test joins the group with the same setup
cleanup: a test cleans up after itself; never depends on order or leftovers
list: `python _echo/client/echo.py tests list`; help: `tests list --help`
adapter: a unit's contribution to tests:adapters (`explain tests:adapters`), the project's own in its local unit; `list FOLDER` gives each test its id and a repo-relative file, `run FOLDER IDS REPORT` writes the report; `tests adapter NAME` proves both, bounded (15s / very-slow+60s, tree killed)
flaky: a test found red that passes at a commit is recorded with `python _echo/client/echo.py tests flaky add ID... --passed C [--red C] --source TEXT` (the journal; no run is changed, an add holds the journal's `flaky` lock so a retry is one record); `tests flaky` and `tests list --json` (field `flaky`) show them
bulk ids: pass a long selection or list with `--ids-file FILE` (one id a line; an empty file is an explicit empty selection, selecting nothing); an unknown id is an error except with `--allow-missing`, which leaves unlisted ids out and `run` reports them missing (`listed: false` in the report)
run --report FILE (not with `--fill`) writes every selected test's final outcome after settle and the journal write: cached marked `cached`, timeouts say `started`, skipped/incomplete never passed; missing ids resolve before `--unmeasured`

## code
new or changed tests need tags (never a speed)
sizing a run: `tests list --json` gives each test `setup`, its group's preparation seconds (count it once per group; 0: unknown), beside `median` and `speed`; `tests run --budget auto` sizes the run's wall budget itself (too-slow bounds + setups once + 60 s)
