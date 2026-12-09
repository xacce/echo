bump: minor

A backlog in the task system, for every consumer. A backlog item is a task labelled `backlog`: no chain, no
dependencies, no test wishes, no model; it lies there until someone sorts it out. `run tasks backlog "title" [--body TEXT]`
(or `add --backlog`) makes one, `list --backlog` lists the ones still lying there, newest first. `release`,
`move ID open` and the runner leave a backlog item alone. plan-tasks takes backlog items as its spec; a chain made
from them closes each item, `run tasks backlog close ID --by CHAIN` (new status `closed`, field `closed_by`;
`backlog reopen ID` undoes it), or drops it with a reason. Studio shows the backlog as its own tab. Agents are told
to look in the tasks knowledge for where work found outside their task goes (the backlog; `finding` stays for a
note on their own chain).

    python _echo/echo.py bundle upgrade
    python _echo/echo.py run tasks backlog adopt

Tasks of the project already labelled `backlog` (made before this) are backlog items now; the runner skips them
at once. `backlog adopt` finishes the job: it removes their dependencies and moves the `open` ones back to `draft`.
An item that other tasks depend on, or that is being worked, is left as it is and listed: break the link
(`run tasks dep ID ON --remove`) or take the label off (`run tasks label ID backlog --remove`) as the case needs.
Restart a running runner (`run runner stop`, then `run runner start --detach`) and Studio picks the new version up
on the next start.
