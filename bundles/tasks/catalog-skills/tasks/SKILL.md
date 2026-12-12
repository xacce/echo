---
name: tasks
description: Make, read, link and move tasks in echo's task system (tasks ...).
---

# Tasks

Every command is `python _echo/client/echo.py tasks <command>` (below: `tasks <command>`); `tasks help` lists them all. Add `--json` to read
output as JSON. The task store is the clone's, shared by the main checkout and every worktree; never edit it by hand.

## Make tasks

    tasks add "Title" --tier middle --type task --label backend --area server --body "What and why; how we know it is done."

It prints the new id. A new task is a `draft`: nothing runs it yet. One task = one piece of work an agent can
finish in one session and check by itself. Say in the body what is done when it is done.

- **Tier**: `--tier junior|middle|senior` is required: the model the runner gives the task (the tasks setting
  `tiers`, set by the project's local unit, says which agent and model each tier is). Junior for mechanical work, middle for
  work along existing patterns, senior for open design or risky changes. Instead of a tier a task may name an agent
  and model directly (`--field agent=codex --field model=gpt-5`), both, never one alone and never with a tier.
  `add` and `release` refuse a task with neither (a release moves none of its tasks then); a backlog item needs none.
  Tasks made before tiers existed: `tasks tier-missing middle` gives a tier to each draft or open one without
  a model. A task type that brings its own model (`own_model` in its `tasks:types` entry) needs none.
- **Order**: `--dep ID` (or `tasks dep ID ON`): the task starts only after ID is done. Tasks without a path
  between them run in parallel, so add only the dependencies that are real.
- **Chains**: no epics; a bigger piece of work is tasks with dependencies, and its last task depends on the
  rest. `tasks release ID` moves ID and every draft it depends on to `open`: the runner may take them.
  Release only when the user says the plan is ready.
- **Static chains**: a released chain is static by default: until its last task is done, no new task or dependency
  touches it, and an agent working on one of its tasks makes no tasks at all (the backlog is not a task). `release ID --dynamic` lets it
  grow (a task added to it starts `open`); `tasks chain ID dynamic` switches it later, on the user's word.
- **Suspend a chain**: `tasks chain ID suspend` (ID: the chain's root or any task in it) puts the whole chain out:
  the runner starts no task and no next step of it; a task running finishes its current step and waits. Statuses
  stay as they are; `list` and `show` mark the chain's tasks `suspended`. `tasks chain ID resume` goes on where
  it stopped; `tasks chains` lists the chains going. A chain that should not start at all: `release ID --suspended`.
  A task added to a dynamic chain is held too. Never move open tasks back to draft for this. Only on the user's word.
- **Sync a chain with dev**: `tasks chain ID sync`, only on the user's word (in the normal flow a chain meets dev
  when it is merged). It suspends the chain and opens a task of the type `sync` outside it (a workflow unit's,
  matt-flow) that pulls dev into the chain; `list`, `show` and `chains` mark the chain suspended for sync #N. When the
  sync is done the chain resumes by itself, unless it was suspended by hand before (`suspend` during the sync keeps it
  out after, `resume` lets it go on after). The sync task dropped: the chain stays suspended.
- **Priority**: the field `priority`, an integer from -10 to 10, 0 by default (`tasks field ID priority N`,
  `--field priority=N` on `add`; other values are refused). `release ID --priority N` sets it on every unfinished
  task of the chain once, replacing what a task had (0 removes the field); a task added to the chain later starts at 0.
  Priority does not follow dependencies: a task waits for its dependencies at their priority, so raise the whole
  chain (`release ID --priority N`), not one task with open dependencies. When the runner has a free place it draws a
  priority level among the ready open tasks at random, each level weighing 1.5 ** priority however many tasks it
  holds, then takes the lowest id of the level: a higher priority is taken more often, a lower one still gets its
  turn. Sessions to continue and `repeat` tasks go first, priority does not choose among them. Not a strict order:
  for that, use dependencies. `list` shows `pN` and flags a `priority` field that is no priority (it counts as 0).
- **Exclusion keys**: work that must never run beside other work (one database, one device, one deploy target) holds
  a key, a word with no spaces or commas. A task type holds keys from its `tasks:types` entry (`"exclusive": ["KEY"]`), a
  task adds its own (`--field exclusive=KEY` or a JSON list), and a chain holds keys as a whole (`tasks chain ID
  exclusive KEY...`, or `release ID --exclusive KEY`; `--remove` takes them away, `chain ID exclusive` alone shows
  them). A task holds its keys from its first start until it is done or dropped (rounds, repeats and its finish
  included; a blocked task keeps them until someone drops it); when it is done, a task depending on it (directly or
  along a dependency path) with the same key, released by then, takes the key over with no gap, so tasks in a row
  with a key hold it from the first's start to the last's done, and nobody slips in between. A dropped one hands
  nothing over. A chain holds from the start of its first task
  until its root is done or dropped. The runner does not start, repeat or continue a task whose key is held elsewhere; when the key
  frees, the waiting task with the highest priority goes, then the lowest id. `list`/`show` say `waits for KEY held by
  #N`, `tasks exclusive` lists held keys and their waiters.
- **Type**: a plain word (`task` by default). Workflow units give some types their own steps (`tasks:types`); use the type
  they tell you to.
- **Fields**: `--field agent=codex --field fallback='["claude:sonnet"]' --field model=gpt-5` or `tasks field ID KEY VALUE`.
  The value is JSON if it parses, else a string. Free form: any key a workflow needs.
- **Sections**: `tasks section ID NAME TEXT` (`--append` adds to it). `--opens-at STATUS` keeps a section out
  of view until the task reaches that status.

## The backlog

What goes into the backlog, and what is a finding, is the rule in the tasks knowledge
(`python _echo/client/echo.py catalog prompt --area tasks`).

    tasks backlog "Title" --body "What and why, where you saw it."

A backlog item is a task marked `backlog`: no chain, no dependencies, no test wishes, no model; it lies there
until someone sorts it out (`tasks list --backlog`, newest first). The runner never takes it, `release` and
`move ID open` refuse it. Sorting it out is planning: a chain made from backlog items closes each of them,
`tasks backlog close ID --by CHAIN` (the id of the chain's last task; `backlog reopen ID` undoes it, and is what an item needs when its chain is dropped); an item
not worth planning is dropped, `tasks move ID dropped --reason "..."`. Writing to the backlog works inside a
static chain too.

## Read

    tasks list --ready            open tasks whose dependencies are done
    tasks list --status work --label backend
    tasks show ID                 everything about one task; `log ID` shows every change

## Work on a task

- Moves follow `tasks statuses`: base ones are draft, open, work, repeat, blocked, done, dropped, closed (a backlog item in a chain); units
  add more (`tasks:workflow`). `dropped` stops a task, also one an agent is running.
  `tasks move ID done --reason "..."`. A refused move says why and where it can go. Run by the runner, your
  move to done hands the task in: it stays `work` until its type's finish (tests, PR) passes, then it is done.
- Found something outside the task? The tasks knowledge says where it goes (the backlog or a finding). Do not fix
  it on the side.
- Write the result into the task: `tasks section ID result "what was done, where, what is left"`.
- When you were started on one task (ECHO_TASK_SCOPE is set) you read your task, what it depends on, the tasks those
  made in turn, for a sync task the chain it syncs, and any backlog item (`show ID`, `list --backlog`); `list` shows only what you work with. You change
  only your task and the ones you made, anything else is refused. In a static chain you make no tasks: what you found
  goes to the backlog.
