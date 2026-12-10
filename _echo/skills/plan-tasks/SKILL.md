---
name: plan-tasks
description: Turn an agreed spec into a chain of draft tasks (vertical slices with test wishes) for the runner.
---

# Plan tasks

Turns a spec or plan the user agreed on into a chain of tasks in echo's task system. Each task is worked by an
agent, gets its test wishes after hand-in, goes to a PR into the chain's branch and through a human check; the
last task brings the chain to main. All of that is done by the workflow; you only shape the tasks.

## 1. Derive the unit of work

Work from the spec in the conversation or the file the user names. Read the code it touches. The user may name
backlog items instead (`python _echo/echo.py run tasks list --backlog`, `show ID`): they are the spec, and what they
leave open you ask about.

A task is one unit of work: what one agent session can finish and check by itself. Before slicing, derive what
that unit is for this spec in this code, from what you read:

- **one result**: one thing that works when the task is done, from the user's side;
- **one check**: the test or manual check that shows it, and what one build-and-check cycle costs here;
- **its reach**: the projects, areas and files one such result touches.

Write the unit as two or three lines with an example task from this spec, and show it to the user. Slice only
after the user agrees with it.

## 2. Slice

Every task is exactly one unit.

- Each task is a **vertical slice**: a narrow but complete path through every layer it needs (data, logic, API,
  UI), working and checkable on its own. Not one layer of many features.
- Bigger than a unit (two results, "and ... and ..." in it, more reach than the unit): split it. Smaller (no
  result of its own, nothing to check by itself): merge it into the task it serves.
- Prefactoring that makes the rest easy comes first, when it is a unit of its own.
- **after**: the tasks that must be merged before this one can start. Only real ones: tasks without a path
  between them run at the same time.
- A wide mechanical change (a rename across the codebase) goes expand, migrate in batches, contract.

## 3. Write each task

- **title**: short, in the project's own terms.
- **body**: what works when it is done, from the user's side, and how we know it works. Constraints and the
  decisions from the spec that matter here.
- **test_wishes**: which behaviours the tests should pin down, the edge cases first. The agent gets them after it
  hands the work in, and then writes the tests.
- Optional **agent**, **model**, **effort**, **fallback** when the task needs a particular one.
- Optional **priority** (an integer from -10 to 10, 0 by default; the runner takes a higher one more often, not strictly first), on
  a task, or on the plan for every task without its own; the slow-tests and last tasks get the highest of them all.
  Only when the user asks for it. Priority does not follow dependencies: a task waits for its dependencies at their
  priority, so raise a chain as a whole (plan `priority`).

## 4. Show the user

A table, one row per task: title, after, its result, how it is checked, files it touches (real paths from the
code you read). A row that is not one unit gets split or merged before you show it. Ask whether the `after`
edges are real and what to merge or split. Iterate until the user agrees.

## 5. Make the tasks

Write the plan to a temporary file and run it:

    {"name": "login", "title": "Login", "tasks": [
      {"key": "api", "title": "Login API", "body": "...", "test_wishes": "..."},
      {"key": "form", "title": "Login form", "body": "...", "test_wishes": "...", "after": ["api"]}
    ]}

    python _echo/echo.py run mattflow plan plan.json

It prints the ids and the release command. The tasks are drafts: nothing runs yet. Run the release command only
when the user says to start.

## 6. Close the backlog items

When the spec came from backlog items, close each of them as soon as the tasks are made: the chain's last task
is the chain,

    python _echo/echo.py run tasks backlog close ID --by CHAIN

An item the plan leaves out on purpose is dropped with the reason:
`python _echo/echo.py run tasks move ID dropped --reason "..."`.
