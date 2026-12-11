bump: minor

matt-flow 26: a chain's merge into dev is three tasks after its chain-end, each holding the exclusion key `dev`
(handed on with no gap): `merge-dev` (agent, senior: merges dev in, resolves conflicts, lost-change check),
`post-merge-tests` (no model: the chain's tests on the merge, hand-in rules; red goes back to merge-dev) and `land`
(no model: push, squash merge, retries, `run tests merged`, `echo:merged-dev`, branch deleted). `run mattflow plan`
prints `merge`, `post_merge`, `land`; land is the chain's root: `run tasks release <land id>`, `backlog close ID --by
<land id>`.
A release holds `dev` and `staging` until done or dropped, blocked too. mattflow's prepare waits are gone: the runner
keeps merges into dev one at a time and apart from a release (`run tasks show` says `waits for dev held by #N`). A
merge-dev now waits for a whole release, and a blocked merge-dev holds dev.

Run `python _echo/echo.py bundle upgrade` (matt-flow 26; needs tasks 16, runner 20). Chains planned before keep their
single merge-dev, which still merges, tests and lands in its finish (`run mattflow finish-merge` stays) and holds
`dev` now. A release blocked before the upgrade holds `dev` and `staging`: finish it (`run mattflow finish-release
ID`) or drop it, or no merge into dev goes on.
