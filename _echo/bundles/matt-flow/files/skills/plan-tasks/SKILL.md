---
name: plan-tasks
description: Turn an agreed spec into a chain of draft tasks (a unit of work, a tier per task, test wishes) for the runner.
---

# Plan tasks

Turns a spec or plan the user agreed on into a chain of tasks in echo's task system. Each task is worked by an
agent, gets its test wishes after hand-in, goes to a PR into the chain's branch and through an owner check; the
last task brings the chain to the dev branch. All of that is done by the workflow; you only shape the tasks.

Never run `mattflow plan` before the user has said yes to the table of step 4. The tasks it makes are drafts, but
they are real tasks in the user's system.

## 1. What a task costs

Every task is its own session with its own slot, its own tests, its own PR and its own owner check, on top of the
work. That fixed cost is paid per task, whatever its size. Too many small tasks cost more than the work in them;
one oversized task fails in the middle and costs a round per failure. Plan so that each task pays for itself.

## 2. Derive the unit of work

Work from the spec in the conversation or the file the user names. Read the code it touches. The user may name
backlog items instead (`python _echo/echo.py run tasks list --backlog`, `show ID`): they are the spec, and what they
leave open you ask about.

Before slicing, derive what one task is for this spec in this code, from what you read:

- **one result**: one thing that works when the task is done, from the user's side;
- **one check**: the test or manual check that shows it, and what one build-and-check cycle costs here;
- **its reach**: the projects, areas and files one such result touches.

Write the unit as two or three lines with an example task from this spec, and **show it to the user first**,
before any slicing. Slice only after the user agrees with it.

## 3. Slice

Every task is exactly one unit. **Merge before you split.**

- Each task is a **vertical slice**: a narrow but complete path through every layer it needs, working and
  checkable on its own. Not one layer of many features.
- Smaller than a unit (no result of its own, nothing to check by itself): merge it into the task it serves.
- Two tasks that change the same code path (the same functions, the same files for the same result): merge them,
  never two tasks fighting over one place.
- Bigger than a unit (two results, "and ... and ..." in it, more reach than the unit): split it, but only after
  merging was tried and the pieces still have a result and a check of their own.
- Prefactoring that makes the rest easy comes first, when it is a unit of its own.
- **after**: the tasks that must be merged before this one can start. Only for tasks that touch the same
  functions. Tasks without a path between them run at the same time, so an `after` for "it feels like the order"
  is a defect.
- A wide mechanical change (a rename across the codebase) goes expand, migrate in batches, contract.

## 4. Pick the tier of each task

Every task needs a tier: the model the runner gives it (`"tiers"` in `_echo/config.json`: junior, middle, senior,
each an agent and a model). The tier is required; without it the plan is refused.

- **junior**: mechanical and well specified: a rename, a config change, a test that copies a neighbour, a doc.
- **middle**: along existing patterns: a field, a command, a check built like the ones next to it.
- **senior**: new design, a change many places depend on, a bug nobody has found the cause of, a risky migration.

When unsure between two tiers, take the higher one and say so in the table: a task that fails costs a round
(its tests, a send-back, the owner check again), and a round of a cheap model costs more than the difference. The
owner check of a task is never below middle, whatever the task's tier: it is the one who catches weak work, so a
junior's work is not checked by a junior. A task that needs a particular agent and model may name both directly
(`agent` and `model`) instead of a tier, never one of them alone and never together with a tier; the pair applies
to the work only, its owner check is tier middle (whoever wants another reviewer sets the check's fields by hand
after the plan).

## 5. Write each task

- **title**: short, in the project's own terms.
- **tier**: junior, middle or senior.
- **body**: what works when it is done, from the user's side, and how we know it works. Constraints and the
  decisions from the spec that matter here.
- **test_wishes**: which behaviours the tests should pin down, the edge cases first. The agent gets them after it
  hands the work in, and then writes the tests.
- Optional **effort** and **fallback** when the task needs them.
- Optional **priority** (an integer from -10 to 10, 0 by default; the runner takes a higher one more often, not strictly first), on
  a task, or on the plan for every task without its own; the chain-end and merge-dev tasks get the highest of them all.
  Only when the user asks for it. Priority does not follow dependencies: a task waits for its dependencies at their
  priority, so raise a chain as a whole (plan `priority`).
- Optional **exclusive** (a key or a list of keys, no spaces or commas): on a task, its work, tests and owner check
  hold the keys in a row (each hands them over to the next, and on to a later task with the same key that comes
  `after` it) and nothing else holding them runs meanwhile; on the plan, the whole chain holds them until its merge. Only when the work truly cannot run beside something (one shared database, one device, one deploy
  target); see docs/design/exclusion.md.

## 6. Show the user

A table, one row per task: title, tier, after, its result, how it is checked, files it touches (real paths from the
code you read). A row that is not one unit gets merged or split before you show it. Ask whether the tiers fit,
whether the `after` edges are real, and what to merge or split. Iterate until the user says yes. Nothing is made
before that.

## 7. Make the tasks

Only after the user's yes. Write the plan to a temporary file and run it. `unit` is the text you showed in step 2
and the user agreed with; every task has a `tier`:

    {"name": "login", "title": "Login", "unit": "One result: ... One check: ... Reach: ...", "tasks": [
      {"key": "api", "title": "Login API", "tier": "middle", "body": "...", "test_wishes": "..."},
      {"key": "form", "title": "Login form", "tier": "junior", "body": "...", "test_wishes": "...", "after": ["api"]}
    ]}

    python _echo/echo.py run mattflow plan plan.json

A plan without `unit`, a task without a tier (or a direct agent and model), and a config without the three tiers are
refused with the reason. The unit is written into every work task and read by its owner check, who judges whether
the work is one such unit. It prints JSON: `chain` (the branch name, not an id), `tasks` (the ids per key), `end`
(the chain-end task, the hand-in), `merge` (the merge-dev task: the chain's last task, the chain's id) and `release`
(the command, with the `merge` id). The tasks are drafts: nothing runs yet. Run the release command only when the user
says to start.

## 8. Close the backlog items

When the spec came from backlog items, close each of them as soon as the tasks are made: the chain's last task
is the chain, the `merge` id `plan` printed (never `end`, never the `chain` branch name),

    python _echo/echo.py run tasks backlog close ID --by MERGE_ID

An item the plan leaves out on purpose is dropped with the reason:
`python _echo/echo.py run tasks move ID dropped --reason "..."`.
