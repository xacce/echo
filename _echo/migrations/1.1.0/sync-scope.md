bump: patch

Bundle `tasks` 23: a sync task's run reads the chain it syncs (field `sync_of`): `tasks show ID` and `tasks list` see
the chain's tasks, whose branches it merges, as its prompt says. Before, it saw only itself ("no task N") and resolved
the conflicts from git log alone. It still changes only itself and what it made.

    python _echo/echo.py bundle upgrade
