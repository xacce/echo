bump: patch

Bundle `tasks` 16 (dev took 15 for its knowledge cut): a session scoped to one task (`ECHO_TASK_SCOPE`) now reads what its dependencies made. Before,
`store.visible()` was its task, the tasks it made and their dependencies, so an owner check on a task that depends
on the one which filed backlog items could see neither them nor `list --backlog`: it took the items for filed
nowhere and sent the work back. It reads its task, what that depends on, the tasks those made in turn (however
deep), and any backlog item by id (`show`) or `list --backlog`; a plain `list` and `export` still show only what
the run works with, so the project's backlog is not noise in them. Changing anything but its own task and the ones
it made is refused as before. The gate is split by name: `own()` says what may change, `readable()` what may be
read, `listed()` what `list` shows.

    python _echo/echo.py bundle upgrade
