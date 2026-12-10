---
name: tasks
description: Make, read, link and move tasks in echo's task system (run tasks ...).
---

# Tasks

Every command is `python _echo/echo.py run tasks <command>`; `--help` lists them all. Add `--json` to read
output as JSON. The database is shared by the main checkout and every slot; never edit it by hand.

## Make tasks

    run tasks add "Title" --tier middle --type task --label backend --area server --body "What and why; how we know it is done."

It prints the new id. A new task is a `draft`: nothing runs it yet. One task = one piece of work an agent can
finish in one session and check by itself. Say in the body what is done when it is done.

- **Tier**: `--tier junior|middle|senior` is required: the model the runner gives the task (the project's
  `"tiers"` in `_echo/config.json` say which agent and model each tier is; the three are always required, a direct
  pair below does not replace them). Junior for mechanical work, middle for work along existing patterns, senior for
  open design or risky changes. Instead of a tier a task may name an agent and model directly
  (`--field agent=codex --field model=gpt-5`), both, never one alone and never with a tier. `add` and `release`
  refuse a task with neither (a release moves none of its tasks then), and `release` also refuses a config without
  the three tiers; a backlog item needs none and takes no tier.
  A fallback names its own agent and model, `"agent:model"`. Tasks made before tiers existed:
  `run tasks tier-missing middle` gives a tier to each draft or open one without a model, rewrites a fallback that
  names an agent alone with the model it inherited, and lists what still needs a person. A task type that brings
  its own model (`own_model` in `tasks.d`) needs none.

- **Order**: `--dep ID` (or `run tasks dep ID ON`): the task starts only after ID is done. Tasks without a path
  between them run in parallel, so add only the dependencies that are real.
- **Chains**: no epics; a bigger piece of work is tasks with dependencies, and its last task depends on the
  rest. `run tasks release ID` moves ID and every draft it depends on to `open`: the runner may take them.
  Release only when the user says the plan is ready.
- **Static chains**: a released chain is static by default: until its last task is done, no new task or dependency
  touches it, and an agent working on one of its tasks makes no tasks at all (the backlog is not a task). `release ID --dynamic` lets it
  grow (a task added to it starts `open`); `run tasks chain ID dynamic` switches it later, on the user's word.
- **Type**: a plain word (`task` by default). Workflow bundles give some types their own steps; use the type
  they tell you to.
- **Fields**: `--field agent=codex --field fallback='["claude:sonnet"]' --field model=gpt-5` or `run tasks field ID KEY VALUE`.
  The value is JSON if it parses, else a string. Free form: any key a workflow needs.
- **Sections**: `run tasks section ID NAME TEXT` (`--append` adds to it). `--opens-at STATUS` keeps a section out
  of view until the task reaches that status.

## The backlog

What goes into the backlog, and what is a finding, is the rule in the tasks knowledge
(`python _echo/echo.py prompt --area tasks`).

    run tasks backlog "Title" --body "What and why, where you saw it."

A backlog item is a task marked `backlog`: no chain, no dependencies, no test wishes, no model; it lies there
until someone sorts it out (`run tasks list --backlog`, newest first). The runner never takes it, `release` and
`move ID open` refuse it. Sorting it out is planning: a chain made from backlog items closes each of them,
`run tasks backlog close ID --by CHAIN` (the id of the chain's last task; `backlog reopen ID` undoes it, and is what an item needs when its chain is dropped); an item
not worth planning is dropped, `run tasks move ID dropped --reason "..."`. Writing to the backlog works inside a
static chain too.

## Read

    run tasks list --ready            open tasks whose dependencies are done
    run tasks list --status work --label backend
    run tasks show ID                 everything about one task; `log ID` shows every change

## Work on a task

- Moves follow `run tasks statuses`: base ones are draft, open, work, repeat, blocked, done, dropped, closed (a backlog item in a chain); bundles
  add more. `dropped` stops a task, also one an agent is running.
  `run tasks move ID done --reason "..."`. A refused move says why and where it can go.
- Found something outside the task? The tasks knowledge says where it goes (the backlog or a finding). Do not fix
  it on the side.
- Write the result into the task: `run tasks section ID result "what was done, where, what is left"`.
- When you were started on one task (ECHO_TASK_SCOPE is set) you see it, the tasks it depends on and the tasks
  you made, and you change only your task and the ones you made. In a static chain you make no tasks: what you
  found goes to the backlog.
