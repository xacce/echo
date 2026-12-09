tasks

tasks: echo task system; !files, !issue tracker
cmd: `python _echo/echo.py run tasks ...`; read `tasks` skill before 1st cmd
new: draft; nothing runs until `run tasks release ID`; release only when user says so
type: `task` (default) = 1 agent session w/ task text; workflow bundles add types; `run tasks statuses` lists statuses, moves, types
released: runner runs if project has one (area `tasks.runner`); else by hand
backlog: work found outside your task, or a person's "put it in the backlog" -> `run tasks backlog "title" [--body TEXT]`; !new task, !chain; item = task marked backlog: no chain/deps/test wishes/model, never released; `list --backlog` newest first; sort out: chain made from items -> `run tasks backlog close ID --by CHAIN` each, or `move ID dropped --reason`
cancel: `run tasks move ID dropped --reason "..."`; running agent stopped
