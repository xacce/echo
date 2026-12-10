bump: minor

Bundle `matt-flow` 16: the chain's hand-in. `run mattflow plan` makes no `tests-slow` task; `chain-end` depends on
every owner check. After its agent hands in, the chain's fast and medium tests run against the dev branch within
`budget_end` (`mattflow` settings, 600 s); tests only too-slow there run again alone (still too-slow: back, 3 times, then blocked). Over the budget: back to the
agent, 3 times, then blocked; red: back to it. Green: the filler takes the time left (at least 3 tests, so it may
run past `budget_end`); each test it lists becomes a draft task (commit, tier middle, the chain's label, no
dependency), or adds the commit to the task already there. It never blocks; its lines, or why it did not run, go
into the section `filler`. Then the PR into the dev branch (its check skips slow and very-slow).

Known gap: slow tests run in no chain; until the release task is built they run nowhere between a chain and dev.

    python _echo/echo.py bundle upgrade

The filler needs `tests` 9 (`--fill`); with an older one the hand-in goes on and `filler` says it did not run.
Chains planned before keep their `tests-slow` task. Restart a running runner (`run runner stop`, then
`run runner start --detach`).
