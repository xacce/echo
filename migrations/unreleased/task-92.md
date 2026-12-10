bump: minor

Bundle `matt-flow` 18, `tests` 14: the chain hands in into the dev branch. `mattflow plan` no longer makes a
`tests-slow` task: the chain-end task depends on every owner check, and slow tests no longer run in a chain (they
run at release). After the chain-end agent hands in, the chain's tests (`--task` against the dev branch), fast and
medium only, run within 10 minutes (`"mattflow": {"budget_end": 600}`); over it: back to the agent to make them
faster; red: back to it, as before. Green: the filler (`run tests run --fill`) fills the time left; its failures
become draft tasks (with the commit and a tier) labelled `chain:<name>` and listed in the chain-end task's section
`filler`, never blocking. Then the PR into the dev branch, whose pre-pr check skips slow and very-slow tests.
`run tests run` takes `ECHO_TESTS_LABEL=L,L`: more labels on the draft tasks it makes.

    python _echo/echo.py bundle upgrade

Restart a running runner (`run runner stop`, then `run runner start --detach`). Chains planned before keep their
`tests-slow` task: it still runs, and its failures still reach the chain-end agent as `slow tests`; their chain-end
runs the new hand-in.
