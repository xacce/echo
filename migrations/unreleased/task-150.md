bump: patch

Bundle `tests` 7: `run tests` reads `<git-common-dir>/echo-tests/runs.jsonl` past records it does not know (it failed
with `KeyError: 'test'`). The journal is shared by the clone's worktrees, so a branch with another version of the
bundle may write other records into it (e.g. a group's wall time) or leave a torn line; they are skipped.

    python _echo/echo.py bundle upgrade
