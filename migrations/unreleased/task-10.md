bump: patch

A `git pull` (merge or rebase), merge or branch checkout that changes `_echo/bundles.json` or `_echo/bundles/` now
fires `echo:bundles-changed` once (it used to fire only inside `bundle install|upgrade|remove`, so a machine that got
new bundles through git never ran it: no `tests deps`, no catalog rebuild). A pull that stopped on a conflict fires
on the commit that concludes it. echo writes its own `post-merge`, `post-checkout` and `post-commit` stubs whether a
trigger binds them or not; with no bundle change they start no Python. A failure is printed and never fails git.
Private mode with the team's `core.hooksPath` still writes no stubs. Not seen: a squash merge, `reset --hard`, a fresh
clone; after one run `python _echo/echo.py trigger run echo:bundles-changed`.

Git hooks are local to each clone: in every clone of the project run `python _echo/echo.py trigger install` once
(`bundle upgrade` and `install` write them too; `prompt` warns while they are missing). A `post-merge`,
`post-checkout` or `post-commit` hook you already had is kept as `<hook>.local` and runs first.
