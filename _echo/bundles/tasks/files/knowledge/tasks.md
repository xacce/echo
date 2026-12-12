tasks

tasks: `python _echo/echo.py run tasks ...`; read the `tasks` skill before the first command
new task: draft; it runs only after `run tasks release ID`, and that only when the user says so
done under the runner: your `move ID done` hands in; task stays work till its finish passes, then done; end your session after it
model: every agent task needs `--tier junior|middle|senior` (or `--field agent=A --field model=M`)
work found outside your task (bug, risk, idea): `run tasks backlog "title" [--body TEXT]`; never a new task, never a fix on the side
note for the others on your chain: `run tasks finding ID "text"`
cancel: `run tasks move ID dropped --reason "..."`; pause a chain: `run tasks chain ID suspend` / `resume`
echo status: `run tasks status` (JSON, bound to `echo:status`; read only, the person's whole picture): one card per chain in flight (or lone task): done/total, step now, what runs, what waits and why, PR; the merge into dev and its phases under dev, a release under staging unless a workflow's bound reporter has it; a workflow's type words/stages/card owner/work+merge fields come from its `tasks.d` (`status_*`), defaults in tasks
exclusion keys (never run together): `run tasks chain ID exclusive KEY...` / `release ID --exclusive KEY`; `run tasks exclusive` lists (docs/design/exclusion.md)
your task run (ECHO_TASK_SCOPE): changes only your task and the tasks it made; reads also what it depends on, what those made, for a sync task the chain it syncs, any backlog item (`show ID`, `list --backlog`)
