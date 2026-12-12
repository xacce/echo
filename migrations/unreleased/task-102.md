bump: minor

`python _echo/echo.py status` now shows the chains in flight. The `tasks` bundle binds an `echo:status` reporter
(`run tasks status`, JSON): every chain in flight, or a task outside a chain, as one card: its name and title,
done/total, the step now (work, tests, owner check, hand-in, merge), what runs (agent, model, minutes), what waits
and why, its PR link. The whole merge into dev is under stage `dev`: merge-dev, the tests after it and land,
each with its plain step; a legacy chain ending at merge-dev reads the same. A release is under `staging` unless a
workflow reports it. Every current wait is named with its task id: a free exclusion key and its holder, a
prepare's text, or a usage limit still running; a dropped, finished, restarted or queued task is not a wait. The
reporter opens the tasks database read only: it creates and writes nothing, and a database from before a table
existed reads it as empty. `run tasks status` is the person's whole picture; a task run may not ask for it (the
trigger does).

The `runner` bundle delivers `runner_lib/live.py`, the read-only view of the runs and the last waiting reason. An old
`runs` table or a bad event loses those details, not the runner's liveness.

Nothing to do beyond the upgrade: `python _echo/echo.py bundle upgrade tasks runner` (and `python echo.py install .`
for echo's own copy). An older `runner` has no `runner_lib/live.py` and the cards say it is too old; without it they
say the steps run by hand.
