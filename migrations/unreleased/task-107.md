bump: minor

Bundle `tests` 14, `studio` 8: `run tests list` says each test's last run and its commit (text: `last
<time> (<result>) at <commit>`; `--json`: `last_run`, `last_commit`, `last_result`). Studio's Tests tab shows id,
group, speed, actuality on the dev branch, last run and its commit; every column sorts on click, actuality first
(least actual on top). A project without the tests bundle has no tests: an empty list, not an error. Draft tasks
are in the task list as before, now named in the page's help and README.
1. `python _echo/echo.py bundle upgrade`.
2. Nothing to convert: old `runs.jsonl` records already carry `at` and `commit`.
3. Restart Studio so the page picks up the new script: `python _echo/echo.py run studio start` (or the next runner
   start updates it).
