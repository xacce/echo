bump: minor

Bundle `tests` 10, `studio` 7: Studio's tests tab shows each test's group, speed, actuality on dev, last run and its
commit, sortable by any of them (by actuality first). `run tests list --json` has two new fields per test: `group`
(empty for a test that is its own group) and `last` (`{result, commit, at, seconds}` of its latest run on any commit,
null when it never ran). A project without the tests bundle gets an empty list from `/api/tests`, not an error. Draft tasks, the filler's and "make test X faster", already show in the task list as `draft`.
1. `python _echo/echo.py bundle upgrade`.
2. Nothing else.
