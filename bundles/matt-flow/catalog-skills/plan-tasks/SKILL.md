---
name: plan-tasks
description: Use before showing any task breakdown, including drafts. Agree on one unit, merge overlapping work, then split into independently verifiable vertical slices.
---

# Plan tasks

Turns a spec or plan the user agreed on into a chain of tasks in echo's task system. Each task is worked by an
agent, gets its test wishes after hand-in, goes through an owner check and its tests, then a PR into the chain's branch; the
last task brings the chain to the dev branch. All of that is done by the workflow; you only shape the tasks.

Apply steps 2 through 4 before showing ANY breakdown, including a rough list, diagram, revised plan or table in chat.
Until the user agrees to the unit, show only the example from step 2. A request to continue or explain the
process does not by itself approve the unit. Once agreed, reuse it while the scope holds.
Never run `matt-flow plan` before the user approves the table in step 6. Draft tasks are real tasks.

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

Every task is exactly one agreed unit. **Merge before you split.** Perform these checks in order.

1. Trace each observable result through the code to its acceptance check. Identify the files and functions
   that must change together. Never derive task boundaries from a list of components, layers, files or agents.
2. Merge work on the same path for the same result. Fold setup, storage, wiring and tests into the result
   they serve whenever they have no independently useful outcome. An `after` edge cannot justify keeping
   such fragments separate. Repeat until no such pair remains.
3. Split a merged candidate only if it exceeds the agreed unit. For each proposed boundary, identify the
   distinct result and check on each side. Each side must work through all needed layers when its predecessors
   have landed, without waiting for a later task to make it usable. If either side fails, redraw the boundary.
   Prefactoring comes first only if it passes the same check. For a wide mechanical migration use expand,
   migrate in batches, contract, verifying compatibility at each step.
4. Compare the remaining tasks pairwise. For each `after`, name the function both tasks change or the
   concrete contract one delivers and the other needs. Explain why the second cannot proceed without it.
   A shared file, model level or preferred order alone is insufficient. Check that tasks left
   parallel can safely change their respective paths. Revisit merges before adding an ordering edge.
5. Before showing the split, verify that every agreed outcome is covered and every row has one result,
   one independent acceptance check and concrete reach. If evidence is missing, inspect the code or ask
   the specific unresolved question. **Do not show a partial or provisional split that fails these checks.**

## 4. Pick the tags of each task

Choose the lowest capable model for each result. Judge the work left once its predecessors have landed.
The complexity of a feature or its first task never determines the level of the whole chain.

- **low** for mechanical, well specified work such as a rename or a small config change.
- **medium** for a field, command or check built along existing patterns.
- **high** for an unresolved design decision, a risky shared invariant, an unexplained bug or a risky migration.

Before assigning **high**, look for work to give **low** and **medium**:

1. Read a nearby implementation and its checks. If a concrete example and a precise acceptance check
   remove the uncertainty, put them in the task and assign the lower level to the whole result.
2. Identify the smallest complete result that resolves the hard part. Look for requested extensions that
   become routine once that result works. Also look for independent work that can proceed in parallel.
3. Give each viable extension to the lowest capable model. Specify its input contract, a pattern to follow,
   its scope and check. Keep these changes out of the high task's body. Add `after` only as step 3 requires.
4. Reapply step 3 to the revised boundaries. Keep essential wiring and acceptance tests with the result
   they prove. Never invent work or split a single result just to fill a model quota.

Example: a high task makes a new estimator usable for one test, including its checks. If requested, a
medium task can then report estimates for a suite using the established single-test query. A low task
can add a requested preset using the now-supported configuration format and verify its classification.
The first task must already deliver a usable estimate without either extension.

Use `agent_tags` only to restrict which instances can run the work. Every listed tag must match.
The work type may supply defaults. The owner check uses its own type defaults, including `review` for its model.
If uncertainty remains, identify the specific risk that rules out a lower level. Resolve missing facts
from the code before escalating. Do not assign high merely because the scope is still vague.

## 5. Write each task

- **title**: short, in the project's own terms.
- **model_tag** and optional **agent_tags** as chosen above.
- **body**: what works when it is done, from the user's side, and how we know it works. Constraints and the
  decisions from the spec that matter here.
- **test_wishes**: which behaviours the tests should pin down, the edge cases first. The agent gets them after it
  hands the work in, and then writes the tests.
- **request** (on the plan, not on a task): what the user asked for in their own words, copied, not retold: every wish,
  limit, number and refusal that concerns this chain, corrections included. The critic judges the plan by it.
- Optional **critic** (on the plan; true or false): whether the chain starts with a critic, over the project's setting
  `critic`. Only when the user asks for it.
- Optional **priority** (an integer from -10 to 10, 0 by default; the runner takes a higher one more often, not strictly first), on
  a task, or on the plan for every task without its own; the chain-end, merge-dev, post-merge-tests and land tasks get the highest of them all.
  Only when the user asks for it. Priority does not follow dependencies: a task waits for its dependencies at their
  priority, so raise a chain as a whole (plan `priority`).
- Optional **exclusive** (a key or a list of keys, no spaces or commas): on a task, its work, tests and owner check hold
  the keys in a row (each hands them over to the next, and on to a later task with the same key that comes `after` it)
  and nothing else holding them runs meanwhile; on the plan, the whole chain holds them until its root is done or
  dropped. Only when the work truly cannot run beside something (one shared database, one device, one deploy target).

## 6. Show the user

Briefly explain which overlapping work you combined and which results you delegated to lower levels.
For every high row, name the remaining risk and what was extracted or why no independent part remains.
If all rows are high, revisit step 4 before presenting the plan. Explain why the concrete lower-level
candidates failed the result, cost or safety checks.
Show one row per task with title, tags, `after` and its reason, observable result, acceptance check and
the paths and functions that task touches. Mark proposed new paths explicitly. A shared file list below
the table cannot replace per-row reach. Repeat steps 3 and 4 after each revision. Ask whether the tags fit,
whether the `after` edges are real, and what to merge or split. Iterate until the user says yes. Nothing is made
before that.

## 7. Make the tasks

Only after the user's yes. Write the plan to a temporary file and run it. `unit` is the text you showed in step 2
and the user agreed with; each work item here specifies a `model_tag`.

Example: the login form and its API deliver one result. Keep them together.

    {"name": "login", "title": "Login", "request": "I want people to sign in with a password and stay signed in after a refresh.", "unit": "One sign-in method. Verify access in a browser. Reach spans the form, endpoint and session store.", "tasks": [
      {"key": "password", "title": "Sign in with a password", "model_tag": "medium", "body": "Connect the form to password verification and session creation. A registered user can open a protected page after signing in.", "test_wishes": "Wrong password leaves the page protected. Valid credentials grant access after refresh."}
    ]}

    python _echo/client/echo.py matt-flow plan plan.json

The plan needs `unit` and valid selection tags after type defaults apply. The unit is written into every work task. It prints JSON: `chain` (the branch name, not an id), `tasks` (the ids per key), `end`
(the chain-end task, the hand-in), `critic` (only when the setting `critic` or the plan's own `critic` is on: the first task; before any work starts it
checks the plan against `request` and the code and may rewrite, add or drop tasks), `merge` (the merge-dev task), `post_merge` (its tests), `land` (the chain's last
task, the chain's id) and `release` (the command, with the `land` id). The tasks are drafts: nothing runs yet. Run the release command only when the user
says to start.

## 8. Close the backlog items

When the spec came from backlog items, close each of them as soon as the tasks are made: the chain's last task
is the chain, the `land` id `plan` printed (never `end` or `merge`, never the `chain` branch name),

    python _echo/client/echo.py tasks backlog close ID --by LAND_ID

An item the plan leaves out on purpose is dropped with the reason:
`python _echo/client/echo.py tasks move ID dropped --reason "..."`.
