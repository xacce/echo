*

## tests
red tests are fixed by a chain: `python _echo/client/echo.py tasks add "Repair red tests" --type tests-repair [--field tests='["ID", ...]'] [--field commit=C]`, released by a person (a sweep makes its own); without the field `tests` it takes the perma red tests (`python _echo/client/echo.py tests perma`)
before planning it runs the reds through ARC at the dev branch's head: a red that passes there is flaky (recorded in the tests journal, off the chain, off perma red with the chain's merge), a missing one leaves, the rest become one work task per test file; all passed: no chain; the work tasks take the fields work_model_tag (default medium) and work_agent_tags
