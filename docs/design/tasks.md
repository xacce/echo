# Tasks, the runner and workflows

Status: design in progress (grilling with the user, 2026-12-07..08); nothing is implemented. Open questions at
the end. Background: [../research/long-tasks.md](../research/long-tasks.md),
[../research/task-management.md](../research/task-management.md).

## Bundles

Three kinds of bundles, each knows only what is below it:

| Bundle | Knows | Does not know |
|---|---|---|
| `tasks` | tasks, dependencies, fields, sections, statuses, findings, hooks, the `tasks` tag and skill | who runs tasks and how |
| runner | tasks: dependencies, statuses, fields (agent, fallback, session); task types and their scripts | workflows, slots, git, PRs, skills |
| a workflow (first: Matt's skills + human check) | its task types and their scripts, its statuses, prompts, branches and PRs; its dialog builds the graph | the runner |

echo's own task tracker is the main backend: agents work only with it. External trackers (GitHub, Jira, ...)
come later as sync and import/export.

Flow: a dialog through a workflow's skills builds a graph of tasks through the `tasks` API; the user tells the
runner to run it; the runner walks the graph, calling each task's type script around the agent.

## `tasks`

- **Task**: id (a number), type, title, labels, areas, fields, sections, status, findings, log. A task may depend on
  other tasks.
- **Epic**: a task that depends on its tasks. To make an epic, make its tasks with dependencies between them and
  a task that depends on them. No separate parent/child relation.
- **Fields**: free key-value data. A task carries which agent should preferably run it and the fallback agents
  (another backend when the first is out of limits or fails).
- **Sections**: free, name -> text. A section can open at a status: shown by `show` from that status on (this is
  how a workflow gives test wishes after hand-in).
- **Statuses**: extensible, see the task graph below. Every change is timed.
- **Findings**: written by agents with a command, kept with the task that wrote them.
- **Hooks**, on echo triggers: `echo:task-created`, `echo:task-changed`, `echo:finding-added`,
  `echo:task-pre-move` (a failing script refuses the move; its text goes to the agent), `echo:task-moved`.
  Scripts get the task id and the old and new status.
- **Commands**: `python _echo/echo.py run tasks add | show | list | edit | move | dep | label | finding | log |
  export | import`, all with `--json`; `list` filters by labels, status, dependencies, text.
- **Tag** `tasks` in the catalog with the `tasks` skill bound to it: how to work with the task system.
  "Create a task" -> the agent takes this tag and uses the API. (Bundles deliver only area-`*` knowledge, so a
  tag, not an area.)
- **Statuses file**: `_echo/scripts/tasks.d/<bundle>.json`, `{"statuses": [...], "moves": [[from, to]]}`, `*` as
  from = any; all files are merged.
- **Storage**: one SQLite database for the repo, `_echo/tasks/tasks.db` in the main checkout, not committed.
  Commands run from a slot find it themselves. Export to JSONL for backup and moving.
- Everything is logged so a task's path can be replayed.

## The task graph

Tasks form a graph built in advance (a dynamic graph, built by scripts, comes later); the runner walks it.

- **Type**: every task has a type, a plain string. Bundles register a script for a type; the first workflow
  registers `human-check`. Everything a workflow does is types and their scripts.
- **Type script**, called twice:
  - `prepare`, before the agent: gets the context (the task, the tasks it depends on with their sections, fields
    and results, the attempt) and returns the agent's input, and optionally the agent and model (default: the
    task's fields);
  - `finish`, after the session: sees the result and may change any task (move it, add to its sections).
  - A type with no script: the input is the task itself, the agent comes from its fields.
- **Statuses**: `tasks` ships `open`, `work`, `repeat`, `blocked` (with a reason), `done`, `dropped`; bundles
  declare more, with the allowed moves between them. No scripts on status moves; the `echo:task-*` hooks stay
  for anything else.
- **Result**: the agent writes its result into its own task (the task's text or a section). How to feed it
  back without sending the whole prompt again: to check.

## Runner

- Runs tasks: takes a ready task (its dependencies done), in dependency order, in parallel when tasks do not
  depend on each other.
- For a task: sets `work`, calls its type's `prepare`, starts the agent (preferred, then fallback when out of
  limits or failing) with the input, keeps the session id in the task's fields. When the session ends: calls
  `finish`, then looks at the task's status for what to do next.
- `repeat`: continues the same session (by its id) with what was added to the task as a new message; a new
  session with the task when the old one cannot continue.
- Crash: the process is gone and the task has not moved: restart; the input says the previous run stopped
  unfinished: look at what was done and continue.
- No timeout by default (the `agents` bundle's 600 s cap is removed, #15).
- Gives the agent only its input; knowledge and skills from the catalog the agent asks for itself.
- Runs the agent with `ECHO_TASK_SCOPE=<id>` (`ECHO_TASK` is taken by slots): then `tasks` commands see only that
  task, the tasks it made and what they depend on, and change only that task and the tasks it made.

## First workflow: Matt's skills + human check

- Dialog (grilling, spec) through Matt's skills, rewritten to build the graph through the `tasks` API.
- A work task: the agent works and hands it in; then the test wishes (the second stage): it writes the test, a
  script checks that a new or changed test exists and passed on the current commit. The agent commits at every
  stage.
- **Human check** is a task of type `human-check` that depends on the work task. Its `prepare` builds the
  checking agent's prompt from the work task (asks it to be critical: concrete fixes, architectural and
  compatibility problems on the table). Its `finish`, when changes are asked: writes them into the work task as
  a person's opinion ("I don't quite like this, here and here it should go differently"), moves the work task
  to `repeat`, moves itself back to `open` and counts the round in its field. After 3 rounds it closes without
  a repeat.
- PR into the epic's branch; when refused, the agent gets what is wrong and fixes it; after 5 refused attempts
  the task is `blocked`.
- Branches: the epic's branch from main, task branches from it, task PRs into it, the epic into main at the end.
  Tests do not rerun on code that already passed.
- Findings of all the epic's tasks: before a task starts, a cheap model (Haiku or opencode, the project chooses)
  selects and compresses the relevant ones into its input; the selection is logged.

Wording rule: what the working agent sees never says "critic", "reviewer", "review stage", "acceptance test"
and the like, and the test wishes are never presented as hidden or as a check on the agent. Words: "test
wishes", "hand in", "findings", "human check".

## Open questions

1. The result path: the agent writes into its task; feeding it to `finish` and back to the agent on `repeat`
   without resending the prompt: to check against each backend's session resume.
2. Visible sessions the user can step into: how the runner starts agents so they can be watched.
3. Import/export format: which standard first (GitHub issues, Jira, Beads JSONL).
4. Bugfixes: own workflow, later.
