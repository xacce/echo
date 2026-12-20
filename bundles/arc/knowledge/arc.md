*

## tests
ARC runs tests at commit C on slots tagged ARC (slots setting `tags`, e.g. {"ARC": "all"}) and reports each test passed or not: `arc request --commit C --id ID [--background]`, `arc list`, `arc show N`. Background requests (sweeps) start only when no foreground request waits, are never preempted and take one slot; task requests are foreground. Background records live in v2 (`requests/v2/N.json`) with a top-level done marker older dispatchers skip; restart the upgraded runner for them.
a task waits for it as a task of type `arc`: fields `tests`, `commit`, `callback` (a command `[unit, command, args...]`, gets {task, request} on stdin); help: `arc request --help`
an explicit request (`--explicit`, a fresh run, outcomes from its report) takes `--budget S`: its run's wall seconds instead of the setting explicit_budget; budgeted requests live in v3 (`requests/v3/N.json`), unseen by dispatchers before api 5. `arc request --key K`: an idempotency key; the request made with K is the answer, never a second one (another commit, tests, mode or budget under K is a conflict)
