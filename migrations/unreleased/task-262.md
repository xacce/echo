bump: minor

tests 19: `--task` selects by the owner catalog (`_echo/tests/owners/`), no longer by the files the branch changed. A task's tests are those of every catalog file the branch brought since it left the dev branch (on a task's branch off its chain's branch: its own and those of the chain's tasks merged before it; on the chain's branch: every task's), plus its new tests not recorded yet (in no catalog file, in a file the branch changed: what `tests owners record` takes). A test the branch only edited that another task or `base.json` owns is not the task's: matt-flow runs it with the project's fast and medium tests after the task's own (or the agent's pick), not as the task's. Every caller of `--task` (the pre-pr check, matt-flow's steps, the tests refresh) follows with no change. matt-flow 24: its help says so. Areas are recorded only; no selection reads them.

Update the bundles:

    python _echo/echo.py bundle upgrade

A project that never seeded the catalog (no `_echo/tests/owners/base.json`) records nothing, so `--task` stays the tests in the files the branch changed until it does, once, on the dev branch with every chain you care about merged:

    python _echo/echo.py run tests owners base
    git add _echo/tests/owners/base.json
    git commit -m "tests: owner catalog base"
