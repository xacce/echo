bump: minor

Bundle `matt-flow` 17: the merge into dev. `run mattflow plan` adds a `merge-dev` task (tier senior) after the
`chain-end` task; it is the chain's last task, the one to release (`plan` prints the command; close backlog items
`--by` it). Its agent merges the chain-end's PR into the dev branch with no person involved: in a slot on the
chain's branch the dev branch is merged in (a merge commit), the agent resolves conflicts keeping both sides. When the
merge changed the chain its tests run again under the hand-in's rules (`budget_end`, too-slow alone, the filler).
Then the PR is squash-merged (refused: dev comes in again, back to the agent, 5 times, then blocked), `run tests
merged CHAIN --into DEV [--conflicts]` hands in the actuality, the chain's branch is deleted and the new core event
`echo:merged-dev CHAIN COMMIT` fires (bind scripts with `python _echo/echo.py trigger add echo:merged-dev
scripts/<script>.py`). The tier `senior` must be in `tiers` of `_echo/config.json`.

    python _echo/echo.py bundle upgrade

Chains planned before have no merge-dev task: their PR into the dev branch is merged by a person, as before. Restart
a running runner (`run runner stop`, then `run runner start --detach`).
