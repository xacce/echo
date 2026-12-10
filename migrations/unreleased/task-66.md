bump: patch

`echo:bundles-changed` now fires by state, not by git ranges: once whenever the bundles in HEAD (`_echo/bundles.json`,
`_echo/bundles/`) differ from the last state this worktree saw (kept in `git rev-parse --git-path
echo-bundles-seen`). A squash merge, a rebase's replayed commits and any commit count; `reset --hard`, a fresh clone
and a project whose `core.hooksPath` holds the team's hooks are caught by echo's commands, which run the same check
first. The state is written only when every script passed, so a failure fires again on the next check; a lock file
next to it keeps two checks from running the scripts at once. Its scripts must stay idempotent.

Cost: the first echo command (or agent session start) in each existing clone and worktree, and in every new one,
fires it once and waits for its scripts (the tests bundle's `deps`, say).

Updating echo with `install` rewrites the stubs of that clone. In every other clone run once:

    python _echo/echo.py trigger install
