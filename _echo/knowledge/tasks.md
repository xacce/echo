tasks

tasks: echo task system; !files, !issue tracker
cmd: `python _echo/echo.py run tasks ...`; read `tasks` skill before 1st cmd
new: draft; nothing runs until `run tasks release ID`; release only when user says so
model: a task for an agent needs --tier junior|middle|senior ("tiers" in _echo/config.json, all 3 always) or a direct agent+model (both, never with a tier); add/release refuse a task without one (backlog and own_model types exempt), release also a config without the tiers; fallbacks name agent:model; old tasks: run tasks tier-missing TIER (rewrites bare fallbacks, lists what needs a person)
type: `task` (default) = 1 agent session w/ task text; workflow bundles add types; `run tasks statuses` lists statuses, moves, types
released: runner runs if project has one (area `tasks.runner`); else by hand
backlog: work found outside your task (bug, risk, idea) or person says "put it in the backlog" -> `run tasks backlog "title" [--body TEXT]`; !new task, !chain, !fix on the side
finding (`run tasks finding ID "text"`) = only a note on your own task's chain for the others on it; anything else found = backlog
backlog item = task labelled backlog: no chain/deps/test wishes/model, never released or run; `list --backlog` newest first
sort out: chain made from items -> `run tasks backlog close ID --by CHAIN` each (`backlog reopen ID` undoes; do it when the chain is dropped: a closed item is not in `list --backlog`), or `move ID dropped --reason`
cancel: `run tasks move ID dropped --reason "..."`; running agent stopped
