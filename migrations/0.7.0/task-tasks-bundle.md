bump: minor
New bundle `tasks`: echo's own task system, `python _echo/echo.py run tasks ...` (tasks with dependencies, fields, sections that open at a status, extensible statuses, findings, log, JSONL export). The database is `_echo/tasks/tasks.db` in the main checkout, not committed. New triggers `echo:task-created`, `echo:task-changed`, `echo:finding-added`, `echo:task-pre-move`, `echo:task-moved`.
1. Optional: `python _echo/echo.py bundle install tasks`.
