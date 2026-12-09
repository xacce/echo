tasks

tasks: echo task system; !files, !issue tracker
cmd: `python _echo/echo.py run tasks ...`; read `tasks` skill before 1st cmd
new: draft; nothing runs until `run tasks release ID`; release only when user says so
type: `task` (default) = 1 agent session w/ task text; workflow bundles add types; `run tasks statuses` lists statuses, moves, types
released: runner runs if project has one (area `tasks.runner`); else by hand
cancel: `run tasks move ID dropped --reason "..."`; running agent stopped
suspend chain: `run tasks chain ID suspend` (ID: root or any task of it); runner starts no task/next step, running task finishes its step then waits; statuses stay; `resume` continues; `list`/`show` mark it, `run tasks chains` lists them; slots stay reserved; a task added to a dynamic chain is held too
release but keep out: `run tasks release ID --suspended`, later `chain ID resume`
priority: field `priority` (integer, default 0; `run tasks field ID priority N`, `release ID --priority N` = whole chain, mattflow plan per task/plan); runner picks ready tasks by weighted chance, x1.5 per point (+-10): higher taken more often, low still taken, equal priority = lowest id first; `list` shows `pN`
not a draft-reset: suspend instead of moving open tasks back to draft and releasing again
