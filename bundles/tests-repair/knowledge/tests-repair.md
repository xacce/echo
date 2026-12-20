*

## tests
red tests are fixed by a chain: `python _echo/client/echo.py tasks add "Repair red tests" --type tests-repair [--field tests='["ID", ...]'] [--field commit=C]`, released by a person (a sweep makes its own); without the field `tests` it takes the perma red tests (`python _echo/client/echo.py tests perma`)
before planning it resolves the dev head SHA and runs the reds fresh and explicitly through ARC there: a red that passes is flaky (recorded in the tests journal; off the chain, and off perma red with the chain's merge, or through a metadata-only PR into dev when there is no repair work), a missing one leaves, skipped or unknown is surfaced and left as it was, only failed/too-slow/timeout become one work task per test file (busy reds are deferred; dev moving restart actualization)
the plan and publication state is kept in the task's field `repair_state` and resumed before release; only the perma store paths and its format stamp are committed; work tasks take work_model_tag (default medium) and work_agent_tags
