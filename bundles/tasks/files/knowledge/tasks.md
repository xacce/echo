tasks

tasks: echo task system; !files, !issue tracker
cmd: `python _echo/echo.py run tasks ...`; read `tasks` skill before 1st cmd
new: draft; nothing runs until `run tasks release ID`; release only when user says so
model: every task for an agent needs `--tier junior|middle|senior` (models: `tiers` in `_echo/config.json`) or a direct `--field agent=A --field model=M` (both, never mixed with a tier); `add` and `release` refuse otherwise (backlog items, types w/ `own_model` exempt; a type's `default_tier` in tasks.d given when none named); old tasks: `run tasks tier-missing TIER`
type: `task` (default) = 1 agent session w/ task text; workflow bundles add types; `run tasks statuses` lists statuses, moves, types
released: runner runs if project has one (area `tasks.runner`); else by hand
backlog: work found outside your task (bug, risk, idea) or person says "put it in the backlog" -> `run tasks backlog "title" [--body TEXT]`; !new task, !chain, !fix on the side
finding (`run tasks finding ID "text"`) = only a note on your own task's chain for the others on it; anything else found = backlog
backlog item = task labelled backlog: no chain/deps/test wishes/model, never released or run; `list --backlog` newest first
sort out: chain made from items -> `run tasks backlog close ID --by CHAIN` each (`backlog reopen ID` undoes; do it when the chain is dropped: a closed item is not in `list --backlog`), or `move ID dropped --reason`
cancel: `run tasks move ID dropped --reason "..."`; running agent stopped
suspend chain: `run tasks chain ID suspend` (ID: root or any task of it); runner starts no task/next step, running task finishes its step then waits; statuses stay; `resume` continues; `list`/`show` mark it, `run tasks chains` lists them; slots stay reserved; a task added to a dynamic chain is held too
release but keep out: `run tasks release ID --suspended`, later `chain ID resume`
sync chain w/ dev: only on user's word (normal flow: conflicts w/ dev settled at merge into dev); `run tasks chain ID sync` -> chain suspended + open task type `sync` (matt-flow) outside chain; marked `suspended #R for sync #N`; synced -> resumes by itself; suspended by hand before (or `suspend` during) -> stays suspended; `resume` during -> goes on after; sync dropped -> chain stays suspended
priority: field `priority`, integer -10..10 (others refused), default 0; `run tasks field ID priority N`; `release ID --priority N` = every unfinished task of chain, replaces own, 0 removes; mattflow plan per task/plan; runner draws a level among ready open tasks, weight 1.5**N per level (not per task), then lowest id of level: higher more often, low still taken; resumes + `repeat` go first, !by priority; `list` shows `pN`, flags a non-priority value (counts 0)
exclusion keys (docs/design/exclusion.md): never run together; by type (tasks.d `"exclusive": {"TYPE": ["KEY"]}`), field `exclusive`, chain `run tasks chain ID exclusive KEY...` / `release ID --exclusive KEY`; held from first start to done/dropped (blocked keeps); done -> handed to a dependent with the key released by then, no gap; dropped hands nothing; chain: first start to root done; `list`/`show`: `waits for KEY held by #N`; `run tasks exclusive` lists
not a draft-reset: suspend instead of moving open tasks back to draft and releasing again
