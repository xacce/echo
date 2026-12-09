bump: minor

A backlog in the task system, for every consumer. A backlog item is a task labelled `backlog`: no chain, no
dependencies, no test wishes, no model; it lies there until someone sorts it out. `run tasks backlog "title" [--body TEXT]`
(or `add --backlog`) makes one, `list --backlog` lists the ones still lying there, newest first. `release` and
`move ID open` refuse a backlog item. plan-tasks takes backlog items as its spec; a chain made from them closes
each item, `run tasks backlog close ID --by CHAIN` (done, with `closed_by` = the chain's id), or drops it with a
reason. Studio shows the backlog as its own tab. Agents are told to write work found outside their task into the
backlog (not a new task, not a chain); `finding` stays for notes to the others on the same feature.

    python _echo/echo.py bundle upgrade

Studio and a running runner pick the new version up on the next start: `run runner stop`, `run runner start --detach`.

Tasks of the project already labelled `backlog` (made before this) are backlog items now. For each of them
(`python _echo/echo.py run tasks list --label backlog`): remove its dependencies (`run tasks dep ID ON --remove`) and,
when it is `open`, move it back (`run tasks move ID draft`), so it is not runnable. A done or dropped one stays as
it is (Studio shows it under Closed).
