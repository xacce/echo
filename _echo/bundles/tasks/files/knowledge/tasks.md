tasks

tasks: echo task system; !files, !issue tracker
cmd: `python _echo/echo.py run tasks ...`; read `tasks` skill before 1st cmd
new: draft; nothing runs until `run tasks release ID`; release only when user says so
type: `task` (default) = 1 agent session w/ task text; workflow bundles add types; `run tasks statuses` lists statuses, moves, types
released: runner runs if project has one (area `tasks.runner`); else by hand
cancel: `run tasks move ID dropped --reason "..."`; running agent stopped
suspend chain: `run tasks chain ID suspend` (ID: root or any task of it); runner starts no task/next step, running task finishes its step then waits; statuses stay; `resume` continues; `list`/`show` mark it, `run tasks chains` lists them; slots stay reserved; a task added to a dynamic chain is held too
release but keep out: `run tasks release ID --suspended`, later `chain ID resume`
priority: field `priority`, integer -10..10 (others refused), default 0; `run tasks field ID priority N`; `release ID --priority N` = every unfinished task of chain, replaces own, 0 removes; mattflow plan per task/plan; runner draws a level among ready open tasks, weight 1.5**N per level (not per task), then lowest id of level: higher more often, low still taken; resumes + `repeat` go first, !by priority; `list` shows `pN`, flags a non-priority value (counts 0)
not a draft-reset: suspend instead of moving open tasks back to draft and releasing again
