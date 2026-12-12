*

## tests
ARC runs tests at a commit on the slots tagged ARC (slots setting `tags`, e.g. {"ARC": "all"}) and says per test whether it passed: `python _echo/client/echo.py arc request --commit C --id ID`, `arc list`, `arc show N`
a task waits for it as a task of type `arc`: fields `tests`, `commit`, `callback` (a command `[unit, command, args...]`, gets {task, request} on stdin); help: `arc request --help`
