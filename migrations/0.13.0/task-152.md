bump: minor

A backlog in the task system. A backlog item is a task labelled `backlog`: no chain, no dependencies, no test wishes,
no model; it lies there until someone sorts it out. `run tasks backlog "title" [--body TEXT]` (or `add --backlog`)
makes one, `list --backlog` lists the ones still lying there, newest first. `release`, `move ID open` and the runner
leave an item alone. plan-tasks takes items as its spec; a chain made from them closes each,
`run tasks backlog close ID --by CHAIN` (new status `closed`, field `closed_by`; `backlog reopen ID` undoes it), or
drops it with a reason. Studio shows the backlog as its own tab. Agents find where work found outside their task
goes in the tasks knowledge.

    python _echo/echo.py bundle upgrade
    python _echo/echo.py run tasks backlog adopt

Upgrade tasks, studio, runner and matt-flow together (Studio reads the `backlog` flag that tasks 10 adds).

Tasks already labelled `backlog` are items now and the runner skips them at once. `backlog adopt` removes their
dependencies and moves the `open` ones back to `draft`; one that other tasks depend on, or that is being worked, is
left and listed: break the link (`run tasks dep ID ON --remove`) or take the label off
(`run tasks label ID backlog --remove`). Run `adopt` also after `run tasks import` of an old export.

Restart a running runner (`run runner stop`, then `run runner start --detach`).
