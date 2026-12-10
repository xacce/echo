bump: minor

Bundle `matt-flow` 16: the chain's hand-in into the dev branch. `run mattflow plan` no longer makes a `tests-slow`
task; the `chain-end` task depends on every owner check. After its agent hands in, the chain's tests (`--task`
against the dev branch) run, fast and medium only, within `budget_end` in the `mattflow` settings of
`_echo/config.json` (600 seconds). Over it: back to the agent to make them faster; red: back to it as before.
Green: the filler (`run tests run --fill`, tests bundle 9) takes the time left; each test it lists (failed,
order-dependent, flaky, too-slow) becomes a draft task with the commit, the tier middle and the chain's label; the
filler never blocks. Then the PR into the dev branch, whose pre-pr check skips slow and very-slow tests. Slow tests
no longer run in a chain.

    python _echo/echo.py bundle upgrade

Chains planned before keep their `tests-slow` task: it still runs and its failures still reach the chain-end task
as `slow tests`. Restart a running runner (`run runner stop`, then `run runner start --detach`).
