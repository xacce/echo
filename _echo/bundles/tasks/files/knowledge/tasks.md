tasks

tasks: `python _echo/echo.py run tasks ...`; read the `tasks` skill before the first command
new task: draft; it runs only after `run tasks release ID`, and that only when the user says so
model: every agent task needs `--tier junior|middle|senior` (or `--field agent=A --field model=M`)
work found outside your task (bug, risk, idea): `run tasks backlog "title" [--body TEXT]`; never a new task, never a fix on the side
note for the others on your chain: `run tasks finding ID "text"`
cancel: `run tasks move ID dropped --reason "..."`; pause a chain: `run tasks chain ID suspend` / `resume`
your task run (ECHO_TASK_SCOPE): changes only your task and the tasks it made; reads also what it depends on, what those made, any backlog item (`show ID`, `list --backlog`)
