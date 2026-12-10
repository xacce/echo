bump: minor

tests 18: a test's owner is kept in git, in `_echo/tests/owners/`: a file per task (`TASK.json`: task, chain, areas, test ids) and `base.json` (the tests there before the catalog, no owner). matt-flow 23: at hand-in, before the tests, the tests on the task's branch in no catalog file become the task's (`run tests owners record`), committed on the task branch by echo. `python _echo/echo.py run tests owners [--task N|--chain C|--area A]` reads it. Adapters are unchanged: they only `list`.

Update the bundles:

    python _echo/echo.py bundle upgrade

Then, once, on the dev branch with every chain you care about merged, seed the catalog with the tests that are there now and commit it (without it `owners record` refuses and each hand-in gets the note `owners`):

    python _echo/echo.py run tests owners base
    git add _echo/tests/owners/base.json
    git commit -m "tests: owner catalog base"

Tests that come into dev later from a branch started before the upgrade have no owner: `owners base` again puts them into `base.json` (it only adds ids in no catalog file).
