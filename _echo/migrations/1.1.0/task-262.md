bump: minor

tests 19: `--task` selects by the owner catalog (`_echo/tests/owners/`), no longer by file: the tests of every catalog file the branch brought since it left the dev branch (a task's branch: its own and those of its chain's tasks merged before it; the chain's branch: every task's), plus its new tests not recorded yet (what `tests owners record` takes). A test the branch only edited that another task or `base.json` owns is not the task's; the new `--edited` adds those to any selection, every speed. Callers of `--task` (pre-pr check, matt-flow, tests refresh) need no change. Areas are recorded only.

matt-flow 24: after the task's own tests, the project's fast and medium ones run with `--edited`, so an edited test runs at the task's step whatever its speed, under that part's budget (over it: the agent picks); with tests older than 19, without `--edited`.

Update the bundles:

    python _echo/echo.py bundle upgrade

Without `_echo/tests/owners/base.json` every test is unrecorded: `--task` is then the tests in the files the branch changed, as before, and says so on stderr each time. Seed the catalog once, on the dev branch with every chain you care about merged:

    python _echo/echo.py run tests owners base
    git add _echo/tests/owners/base.json
    git commit -m "tests: owner catalog base"
