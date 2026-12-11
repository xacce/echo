tasks

tasks: `python _echo/echo.py run tasks ...`; read the `tasks` skill before the first command
new task: draft; it runs only after `run tasks release ID`, and that only when the user says so
model: every agent task needs `--tier junior|middle|senior` (or `--field agent=A --field model=M`)
work found outside your task (bug, risk, idea): `run tasks backlog "title" [--body TEXT]`; never a new task, never a fix on the side
note for the others on your chain: `run tasks finding ID "text"`
cancel: `run tasks move ID dropped --reason "..."`; pause a chain: `run tasks chain ID suspend` / `resume`
echo status: `run tasks status` (JSON, bound to `echo:status`): one card per chain in flight (or lone task): done/total, step now, what runs, what waits and why, PR
