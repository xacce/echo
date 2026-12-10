bump: minor

Bundle `matt-flow` 18, `tests` 12: stale tests get a refresh task. matt-flow binds `mattrefresh.py merged-dev` to
`echo:merged-dev`: after each merge into the dev branch, tests at or below actuality 0.5 on dev (measured, not
very-slow) and no `tests-refresh` task that is not gone make a draft task of that type; fast and medium tests whose
times add up to over 70% of `budget_release` (1800 s) make a draft "make the tests faster" (tier middle). Drafts only:
a person releases them. A refresh task runs without a model on the dev branch's head in a slot (branch
`refresh/ID`): the filler within `budget_refresh` (600 s), each failing test becomes a draft fix task with the commit.
New `run tests merged BRANCH --into B --no-decay` (a run on a side branch that merged no code: nothing decays).
A tests bundle older than 12 makes the hook an error in the merge's section. Settings in "mattflow" of
`_echo/config.json`: budget_refresh, budget_release, release_parallel, draft_pause_hours.

    python _echo/echo.py bundle upgrade

Restart a running runner.
