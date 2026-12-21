bump: patch
Generated launchers choose their Python by platform: `python` on Windows (a bare `python3` there is often the
Store stub), `python3` elsewhere. The git hook stubs, the `echo-install` shim and `api.python_launcher()` use it;
the next `echo-install init`, `attach` or `use` rewrites a project's stubs and `echo-install self` rewrites the shim.

One-time upgrade for an existing non-Windows install: the previous `echo-install` would write its old `python`
launchers back during `self` or `use`. First run this release's `get-echo.py` with `python3` against the existing
`ECHO_HOME`; it installs the new core and rewrites `bin/echo-install` with the new writer. Then run the refreshed
`echo-install use` for each project (or `attach` if the project is already on this release), so the new writer
rewrites the hook stubs and sync rewrites the session hook. On Windows the old and new launchers are both `python`;
nothing to do.

A project that tracks echo's generated `.codex/hooks.json`: untrack it (`git rm --cached .codex/hooks.json`) and
commit `.codex/.gitignore` containing `/hooks.json`, so `.codex/` stays and sync writes the hook locally; keep any
user-owned settings you had in the file, sync preserves the keys it does not own. A previously synced worktree's
registry lets sync rewrite the restored hook. A checkout without a sync registry still has the old file after
`git rm --cached`: remove its old generated `hooks.SessionStart` entry first (keeping other settings), so sync does
not refuse it as foreign. `sync` then succeeds with a clean `git status` in both.
