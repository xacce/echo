bump: patch

Bundle `tasks` 15: a session scoped to one task (`ECHO_TASK_SCOPE`) now reads what its dependencies made. Before,
`store.visible()` was its task, the tasks it made and their dependencies, so an owner check on a task that depends
on the one which filed backlog items could see neither them nor `list --backlog`: it took the items for filed
nowhere and sent the work back. It reads its task, what that depends on, the tasks those made in turn, and every
backlog item (`list --backlog`, `show ID`). Changing anything but its own task and the ones it made is refused as
before.

    python _echo/echo.py bundle upgrade
