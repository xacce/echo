*

## tests
ARC runs tests at a commit on the slots tagged ARC (slots setting `tags`, e.g. {"ARC": "all"}) and says per test whether it passed: `python _echo/client/echo.py arc request --commit C --id ID [--background]`, `arc list`, `arc show N`; a background request (a sweep's) starts only when no foreground request waits, is never preempted and holds one slot (a foreground one waits for the slot it frees); a task's requests are foreground; background requests sit in the store's v2 queue (`requests/v2/N.json`) with a top-level done reservation, so older dispatchers cannot start them and their ids are not reused (they still run legacy top-level foreground requests); stop the runner, upgrade and start it again so the new serve and exec run background requests
a task waits for it as a task of type `arc`: fields `tests`, `commit`, `callback` (a command `[unit, command, args...]`, gets {task, request} on stdin); help: `arc request --help`
