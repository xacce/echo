bump: minor

Bundle `matt-flow` 17: the merge into dev. `run mattflow plan` adds a `merge-dev` task (tier senior) after
`chain-end`; it is the chain's last task, the one to release (`plan` prints the command; close backlog items `--by`
it). Its agent merges the chain's PR into the dev branch, no person involved, one merge-dev at a time: dev is merged
into the chain's branch (a merge commit), the agent resolves conflicts keeping both sides; no change of either side
may be lost (field `changed_on_purpose` names a file changed on purpose). The tests rerun under the hand-in's rules
when the merge changed the chain; dev is fetched again around them. Then a squash merge; refused: blocked (closed,
permission), back to the agent (conflicts) or retried later without a model (`merge_retry_seconds`, 60). After:
`run tests merged`, the new core event `echo:merged-dev CHAIN COMMIT` (the PR's merge commit; bind with `python
_echo/echo.py trigger add echo:merged-dev scripts/<script>.py`), the branch deleted. A cut finish: `run mattflow
finish-merge TASK`. The tier `senior` must be in `tiers` of `_echo/config.json`.

    python _echo/echo.py bundle upgrade

Chains planned before have no merge-dev task: a person merges their PR, as before. Restart a running runner.
