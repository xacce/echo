---
name: plan-tasks
description: Turn an agreed spec into a chain of draft tasks (vertical slices with test wishes) for the runner.
---

# Plan tasks

Turns a spec or plan the user agreed on into a chain of tasks in echo's task system. Each task is worked by an
agent, gets its test wishes after hand-in, goes to a PR into the chain's branch and through a human check; the
last task brings the chain to main. All of that is done by the workflow; you only shape the tasks.

## 1. Slice

Work from the spec in the conversation or the file the user names. Read the code it touches.

- Each task is a **vertical slice**: a narrow but complete path through every layer it needs (data, logic, API,
  UI), working and checkable on its own. Not one layer of many features.
- Each fits one session of one agent. Prefactoring that makes the rest easy comes first.
- **after**: the tasks that must be merged before this one can start. Only real ones: tasks without a path
  between them run at the same time.
- A wide mechanical change (a rename across the codebase) goes expand, migrate in batches, contract.

## 2. Write each task

- **title**: short, in the project's own terms.
- **body**: what works when it is done, from the user's side, and how we know it works. Constraints and the
  decisions from the spec that matter here.
- **test_wishes**: which behaviours the tests should pin down, the edge cases first. The agent gets them after it
  hands the work in, and then writes the tests.
- Optional **agent**, **model**, **effort**, **fallback** when the task needs a particular one.

## 3. Show the user

A numbered list: title, after, what it delivers. Ask whether the size is right, whether the `after` edges are
real, what to merge or split. Iterate until the user agrees.

## 4. Make the tasks

Write the plan to a temporary file and run it:

    {"name": "login", "title": "Login", "tasks": [
      {"key": "api", "title": "Login API", "body": "...", "test_wishes": "..."},
      {"key": "form", "title": "Login form", "body": "...", "test_wishes": "...", "after": ["api"]}
    ]}

    python _echo/echo.py run mattflow plan plan.json

It prints the ids and the release command. The tasks are drafts: nothing runs yet. Run the release command only
when the user says to start.
