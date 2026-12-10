bump: minor

New core setting `branches` in `_echo/config.json`: `{"branches": {"dev": "NAME", "staging": "NAME"}}`. The dev
branch is what `pr start`, `pr open`, slots, `tests --task` and matt-flow chains start from and go into. The staging
branch is the publishing one: read and validated, unused until the release step, so work cannot reach main from a
separate dev yet. Both default to the repo's main branch. A branch must exist on origin (`pr start`, slots,
`tests --task` and new chains say so and print the `git push` that creates it). Roles this core does not know are
ignored, so an older core runs a newer config; names of `dev` and `staging` are checked. The setting lives in the
main checkout's `_echo/config.json`, like `pr.gh_user`, not in a slot's older copy. The pre-push check lets main and
dev through; a broken setting never blocks a push.

Bundles pr 6, slots 10, tests 10 and matt-flow 15 require core 4. Update the core first (`python echo.py install .`),
then the bundles; `bundle upgrade` on an older core stops before changing anything:

    python _echo/echo.py bundle upgrade

Branches started before this have no `branch.<B>.echo-base`, so `pr open` on one now goes into dev; keep it on main
with `git config branch.<B>.echo-base main`. Create a dev branch on origin with
`git fetch origin && git push origin origin/main:refs/heads/dev`.
