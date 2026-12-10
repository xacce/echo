bump: patch

`echo:bundles-changed` now fires by state, not by git ranges: once whenever the bundles in HEAD (`_echo/bundles.json`,
`_echo/bundles/`) differ from the last state this worktree saw (kept in `git rev-parse --git-path
echo-bundles-seen`). A squash merge, a rebase's replayed commits and any commit count; `reset --hard`, a fresh clone
and a project whose `core.hooksPath` holds the team's hooks are caught by `prompt`, which runs the same check. The
first check in a worktree fires once. Its scripts must stay idempotent.

A hook stub written by an older echo now counts as missing (it used to pass as installed): `prompt` says
"git hooks missing or stale". Rewrite the stubs in every clone (catalog 10 brings the `prompt` check):

    python _echo/echo.py bundle upgrade
    python _echo/echo.py trigger install
