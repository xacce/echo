bump: minor

`python _echo/echo.py status` now shows the chains in flight. The `tasks` bundle binds an `echo:status` reporter
(`run tasks status`, JSON): every chain in flight, or a task outside a chain, as one card: the chain's name, its
done/total, the step now (work, tests, owner check, hand-in, merge), what runs (task, agent and model, minutes),
what waits and why (dependencies not done, a dependency dropped, a suspended chain, the text a prepare asked to wait
with, a usage limit), and the PR link. A chain whose step now is the merge into dev is reported under stage `dev`; a
finished chain is not reported. The reporter opens the tasks database read only: it creates and writes nothing.
The `runner` bundle delivers `runner_lib/live.py`, the read-only view of the runs in flight and the last waiting
reason the reporter uses.

Nothing to do beyond the upgrade: `python _echo/echo.py bundle upgrade tasks runner` (and `python echo.py install .`
for echo's own copy). Upgrade `runner` too: a `tasks` 16 project still on runner 18 has no `runner_lib/live.py`, and
the cards then say that the runner bundle is too old to show its runs until it is upgraded. Without the runner
bundle at all the cards say that the steps run by hand.
