tasks

tasks: `python _echo/client/echo.py tasks ...`; read the `tasks` skill before the first command
new task: draft; it runs only after `tasks release ID`, and that only when the user says so
done under the runner: your `move ID done` hands in; task stays work till its finish passes, then done; end your session after it
selection: use `--model-tag low|medium|high` and optional repeated `--agent-tag TAG` unless the task type supplies the tags
work found outside your task (bug, risk, idea): `tasks backlog "title" [--body TEXT]`; never a new task, never a fix on the side
note for the others on your chain: `tasks finding ID "text"`
cancel: `tasks move ID dropped --reason "..."`; pause a chain: `tasks chain ID suspend` / `resume`
status: `tasks status` (JSON, read only, the person's whole picture): one card per chain in flight (or lone task): done/total, step now, what runs, what waits and why, PR; the merge into dev under dev; a type's step word, stage and card owner come from its `tasks:types` entry
exclusion keys (never run together): `tasks chain ID exclusive KEY...` / `release ID --exclusive KEY`; `tasks exclusive` lists
your task run (ECHO_TASK_SCOPE): changes only your task and the tasks it made; reads also what it depends on, what those made, for a sync task the chain it syncs, any backlog item (`show ID`, `list --backlog`)
a maker that may retry (a service, a script after a stop): `tasks add ... --key K` makes at most one task with K; asked again with the same task it prints that task's id (`--json`: {id, new}), asked as another task it is an error; `tasks release ID --key K` releases only the task made with K, unchanged; a release is all or nothing (one transaction; drafts changed after its checks release none)
