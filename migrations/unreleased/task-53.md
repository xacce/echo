bump: minor

matt-flow 26: a chain's merge into dev is three tasks after chain-end, each holding the exclusion key `dev`, handed
on with no gap: `merge-dev` (agent: merge, conflicts, lost-change check), `post-merge-tests` (the chain's tests on
the merge; red goes back to merge-dev) and `land` (push, squash merge, retries, `run tests merged`,
`echo:merged-dev`). Land is the chain's root: `run tasks release <land id>`. The runner keeps merges into dev one at
a time and apart from a release (keys `dev`, `staging`); mattflow's prepare waits are gone.

What changes:
- A blocked task keeps its keys. One blocked merge-dev, post-merge-tests or land (five flaky status-check refusals
  block land), or one blocked release, stops every merge into dev until a person acts: fix it and `run tasks move ID
  open`, or `run tasks move ID dropped`. Before, neither a blocked merge-dev nor a blocked release held chains back.
- A release holds `dev` until done: through the staging merge and `version make`, not only up to its push to dev.
- plan and the merge/release prepare refuse a runner older than 20 (matt-flow has no lock of its own any more).

Run `python _echo/echo.py bundle upgrade` (matt-flow 26; tasks 16, runner 20). Chains planned before keep their
single merge-dev (no field `land`): it merges, tests and lands in its finish (`run mattflow finish-merge` stays).
A release blocked before the upgrade holds `dev`: finish it (`run mattflow finish-release ID`) or drop it.
