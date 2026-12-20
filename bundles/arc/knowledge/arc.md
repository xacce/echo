*

## tests
ARC runs tests at commit C on slots tagged ARC (slots setting `tags`, e.g. {"ARC": "all"}) and reports each test passed or not: `arc request --commit C --id ID [--background]`, `arc list`, `arc show N`. Background requests (sweeps) start only when no foreground request waits, are never preempted and take one slot; task requests are foreground. Background records live in v2 (`requests/v2/N.json`) with a top-level done marker older dispatchers skip; restart the upgraded runner for them.
a task waits for it as a task of type `arc`: fields `tests`, `commit`, `callback` (a command `[unit, command, args...]`, gets {task, request} on stdin); help: `arc request --help`
an explicit request (`--explicit`, a fresh run, outcomes from its report) takes `--budget S|auto` (auto: sized by the run from its tests); `arc request --list` runs `tests list --json` at a commit through ARC's slots (`arc rows N`); both live in v3, unseen by dispatchers before api 5 (show says so while one holds the queue). `--key K`: an idempotency key; the request made with K is the answer, never a second one (other commit, tests, mode or budget: a conflict)
a keyed request is found by `arc show --key K` (none: an error, nothing made); a listing's caller drops its rows once it saved them: `arc rows N --drop`
