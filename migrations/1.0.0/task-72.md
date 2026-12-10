bump: minor

Bundle `tests` 10, `studio` 7: Studio's tests tab shows each test's group, speed with its median, state on HEAD,
actuality on dev, last run and its commit, sortable by any column (until a header is clicked: the least actual on dev
first, or the least recently run while every actuality is equal). `run tests list --json` has new fields per test:
`group` (`NAME:GROUP`; the test's own id when it has no group), `group_size`, and `last` (`{result, commit, at,
seconds}` of the latest run in the clone's journal: any commit, any branch; `at` is local time without a zone; null
when it never ran). A project whose tests bundle is older than Studio's shows "unknown" where those fields are missing
(not "never run") and says to upgrade it. A project without the tests bundle gets an empty list from `/api/tests`, not
an error. Draft tasks (hand-made ones now; the filler's and "make test X faster" when they exist) show in the task list
as `draft`: the tab's default filters hide none of them.
1. `python _echo/echo.py bundle upgrade`.
2. Nothing else.
