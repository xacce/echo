bump: patch

A `git pull` (merge or rebase), merge or branch checkout that changes `_echo/bundles.json` or `_echo/bundles/` now
fires `echo:bundles-changed` once (it used to fire only inside `bundle install|upgrade|remove`, so a machine that got
new bundles through git never ran it: no `tests deps`, no catalog rebuild). A pull that stopped on a conflict fires
on the commit that concludes it. echo writes its own `post-merge`, `post-checkout` and `post-commit` stubs whether a
trigger binds them or not; with no bundle change they start no Python. A failure is printed and never fails git.
Not seen: a squash merge, `reset --hard`, a fresh clone; after one run
`python _echo/echo.py trigger run echo:bundles-changed`.

Git hooks are local to each clone: in every clone of the project run `python _echo/echo.py trigger install` once
(`bundle upgrade` and `install` write them too; `prompt` warns while they are missing). A `post-merge`,
`post-checkout` or `post-commit` hook you already had is kept as `<hook>.local` and runs first.

A project whose `core.hooksPath` points at the team's tracked hooks (shared or private mode) gets none of echo's own
stubs there, only those for hooks a trigger binds, as before: it gets no pull event. Run
`python _echo/echo.py trigger run echo:bundles-changed` after a pull that changed the bundles, or bind
`git:post-merge` / `git:post-checkout` yourself if the team agrees to echo's stubs in its hooks.
