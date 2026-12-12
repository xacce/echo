bump: patch

Bundle `tasks` 23: firing an `echo:task-*` trigger puts back only the variables it set or dropped. Before, it cleared
the environment and refilled it, which on Windows drops a variable set to the empty string: in an agent's session
(GIT_CONFIG_VALUE_0 empty) every git started after a task move in the same process died with `missing config value`.

    python _echo/echo.py bundle upgrade
