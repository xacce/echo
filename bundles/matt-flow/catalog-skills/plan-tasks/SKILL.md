---
name: plan-tasks
description: Turn an agreed spec into a chain of draft tasks (a unit of work, selection tags, test wishes) for the runner.
---

# Plan tasks

Turns a spec or plan the user agreed on into a chain of tasks in echo's task system. Each task is worked by an
agent, gets its test wishes after hand-in, goes through an owner check and its tests, then a PR into the chain's branch; the
last task brings the chain to the dev branch. All of that is done by the workflow; you only shape the tasks.

Never run `matt-flow plan` before the user has said yes to the table of step 4. The tasks it makes are drafts, but
they are real tasks in the user's system.

## 1. What a task costs

Every task is its own session with its own slot, its own tests, its own PR and its own owner check, on top of the
work. That fixed cost is paid per task, whatever its size. Too many small tasks cost more than the work in them;
one oversized task fails in the middle and costs a round per failure. Plan so that each task pays for itself.

## 2. Derive the unit of work

Work from the spec in the conversation or the file the user names. Read the code it touches. The user may name
backlog items instead (`python _echo/client/echo.py tasks list --backlog`, `show ID`): they are the spec, and what they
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

## 4. Pick the tags of each task

Use the project's model tags. The supplied names are:

- **low** for mechanical, well specified work such as a rename or a small config change.
- **medium** for a field, command or check built along existing patterns.
- **high** for design, widely shared code, an unexplained bug or a risky migration.

Use `agent_tags` only to restrict which instances can run the work. Every listed tag must match.
The work type may supply defaults. The owner check uses its own type defaults, including `review` for its model.
When unsure, choose the higher model tag and explain why in the table.

## 5. Write each task

- **title**: short, in the project's own terms.
- **model_tag** and optional **agent_tags** as chosen above.
- **body**: what works when it is done, from the user's side, and how we know it works. Constraints and the
  decisions from the spec that matter here.
- **test_wishes**: which behaviours the tests should pin down, the edge cases first. The agent gets them after it
  hands the work in, and then writes the tests.
- Optional **priority** (an integer from -10 to 10, 0 by default; the runner takes a higher one more often, not strictly first), on
  a task, or on the plan for every task without its own; the chain-end, merge-dev, post-merge-tests and land tasks get the highest of them all.
  Only when the user asks for it. Priority does not follow dependencies: a task waits for its dependencies at their
  priority, so raise a chain as a whole (plan `priority`).

## 6. Show the user

A table, one row per task: title, tags, after, its result, how it is checked, files it touches (real paths from the
code you read). A row that is not one unit gets merged or split before you show it. Ask whether the tags fit,
whether the `after` edges are real, and what to merge or split. Iterate until the user says yes. Nothing is made
before that.

## 7. Make the tasks

Only after the user's yes. Write the plan to a temporary file and run it. `unit` is the text you showed in step 2
and the user agreed with; each work item here specifies a `model_tag`.

    {"name": "login", "title": "Login", "unit": "One result: ... One check: ... Reach: ...", "tasks": [
      {"key": "api", "title": "Login API", "model_tag": "medium", "body": "...", "test_wishes": "..."},
      {"key": "form", "title": "Login form", "model_tag": "low", "body": "...", "test_wishes": "...", "after": ["api"]}
    ]}

    python _echo/client/echo.py matt-flow plan plan.json

The plan needs `unit` and valid selection tags after type defaults apply. The unit is written into every work task. It prints JSON: `chain` (the branch name, not an id), `tasks` (the ids per key), `end`
(the chain-end task, the hand-in), `merge` (the merge-dev task), `post_merge` (its tests), `land` (the chain's last
task, the chain's id) and `release` (the command, with the `land` id). The tasks are drafts: nothing runs yet. Run the release command only when the user
says to start.

## 8. Close the backlog items

When the spec came from backlog items, close each of them as soon as the tasks are made: the chain's last task
is the chain, the `land` id `plan` printed (never `end` or `merge`, never the `chain` branch name),

    python _echo/client/echo.py tasks backlog close ID --by LAND_ID

An item the plan leaves out on purpose is dropped with the reason:
`python _echo/client/echo.py tasks move ID dropped --reason "..."`.
