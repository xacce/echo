bump: minor

tests 21, matt-flow 34, new bundle tests-repair 1: perma red tests. `run tests perma add ID --why TEXT` marks a test perma red (_echo/tests/perma_red.json, commit it): no selection and no filler takes it but the task that fixes it. A `tests-repair` task (bundle tests-repair, started by a person) plans and releases a chain for them, one work task per test file with the tests bound to it (`tests owners bind`); its tests step runs only those. Nothing to do on upgrade; `python _echo/echo.py bundle install tests-repair` to use it.
