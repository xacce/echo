bump: minor

Bundle `tests` 14, `studio` 8: `run tests list` says each test's last run and its commit (text: `last
<time> (<result>[, filler]) at <commit>`; `--json`: `last_run`, `last_commit`, `last_result`, `last_filler`).
Studio's Tests tab shows id, group, speed, actuality on the dev branch, last run (a filler run is marked) and its
commit; every column but Commit sorts on click, actuality first (least actual on top). A project without the tests
bundle has no tests: an empty list, not an error; a project folder that is gone is shown as missing. Draft tasks
are in the task list as before; README and docs/design/studio.md say so.
1. `python _echo/echo.py bundle upgrade`.
2. Nothing to convert: old `runs.jsonl` records already carry `at` and `commit`.
3. Restart Studio so the page picks up the new script: `python _echo/echo.py run studio start` (or the next runner
   start updates it).
