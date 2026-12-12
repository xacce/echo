bump: minor

`python _echo/echo.py status` shows the chains in flight through the `tasks` bundle's `echo:status` reporter
(`run tasks status`, JSON, read only): every chain, or a task outside one, as a card with its title,
done/total, the step now, what runs, what waits and why, and its PR link. The whole merge into dev is under stage
`dev`; a unit whose task names another bundle as its card owner (with a bound reporter) is delegated whole (a
release under `staging`): no card here, but its key waits and blocked state stay as the stage's hold. Each current
wait is named with its task id, a pending session's, and only current facts: this runner's start (by event id),
that backend's unexpired limit. A workflow's words, stages, card owner, roles and fields come from its
`tasks.d`, read after the tasks defaults so it overrides them.

The reporter opens the tasks database read only; an absent old table is empty, any other read error is raised.
`run tasks status` is the person's whole picture; a task run may not ask for it.

`runner_lib/live.py` (the runner bundle, optional) is the read-only snapshot: runs, waits, limits, alive. An old
`runs` table loses the runs, not the liveness; a stopped runner is never called running.

Nothing to do beyond the upgrade: `python _echo/echo.py bundle upgrade tasks runner` (and `python echo.py install .`
for echo's own copy). An older `runner` has no `runner_lib/live.py` and the cards say it is too old; without it they
say the steps run by hand.
