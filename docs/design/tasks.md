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
- **No epics**: only tasks and dependencies. A chain of tasks is closed by its last task; the graph says the
  rest.
- **Draft**: a new task is `draft`, outside the runner's pool. `run tasks release ID` moves the task and
  everything it depends on (transitively) from `draft` to `open`: one command releases a whole chain.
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
- **Statuses**: `tasks` ships `draft`, `open`, `work`, `repeat`, `blocked` (with a reason), `done`, `dropped`; bundles
  declare more, with the allowed moves between them. No scripts on status moves; the `echo:task-*` hooks stay
  for anything else.
- **Result**: the agent writes its result into its own task (the task's text or a section). How to feed it
  back without sending the whole prompt again: to check.

## Runner

One runner per project (bundle `runner`), many threads: `run runner start [--threads 8]`. A second start does
not run; it prints the status of the running one. It knows tasks, statuses, type scripts and agents; nothing of
slots, git or PRs.

- **Pool**: `open` tasks whose dependencies are `done`. A thread takes one (moves it to `work`, a short write;
  with several runners one day, whoever moves first gets it).
- For a task: calls its type's `prepare`, starts the agent (preferred, then fallback when out of limits or
  failing) with the input and `ECHO_TASK_SCOPE=<id>`, keeps the run in the database. When the session ends:
  calls `finish`, then looks at the task's status for what to do next.
- `repeat`: continues the same session (by its id) with what was added to the task as a new message; a new
  session with the task when the old one cannot continue.
- **Long tasks**: no timeout (the `agents` bundle's 600 s cap is removed, #15); 20-hour tasks are normal. All
  state is in the database, not in the runner's memory: after a crash or a restart the runner finds its
  unfinished runs and continues the same sessions.
- **Cancel**: a task moved to `dropped` while running: the runner sees it within seconds (it rereads the
  statuses of its runs), stops the agent with its child processes, logs it.
- **Stuck agent**: every agent writes its chat to a file (claude under `~/.claude/projects/`, codex and opencode
  their own); the runner knows the file from the session id. Stuck = the chat file has not grown for 30 min and
  no child command is running, or one command runs longer than 4 h (both settable). First time: stop the agent,
  continue the same session with "you were stuck on ..., continue". Again: the task goes to `blocked` with the
  reason. The runner does not judge what the agent does (looping is not its business); no model calls, so
  watching costs no tokens.
- **Log**: in the database, a table of runner events (took a task, started an agent, fallback, stuck, cancel,
  crash, finished). Events older than 30 days are deleted by the runner (settable).
- **Status for outside software**: `run runner status --json`: is the runner alive (it writes a heartbeat
  every few seconds; none = dead), threads, the runs in work with task, agent, model, session id, chat file
  path, start time, duration, last activity. An outside program opens the chat by the session id and path, or
  reads the database directly (reads do not block writes).
- Gives the agent only its input; knowledge and skills from the catalog the agent asks for itself.
- `ECHO_TASK_SCOPE=<id>` (`ECHO_TASK` is taken by slots): `tasks` commands see only that task, the tasks it made
  and what they depend on, and change only that task and the tasks it made.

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
- PR into the chain's branch; when refused, the agent gets what is wrong and fixes it; after 5 refused attempts
  the task is `blocked`.
- Branches: the chain's branch from main, task branches from it, task PRs into it, the chain into main at its last task.
  Tests do not rerun on code that already passed.
- Findings of all the chain's tasks: before a task starts, a cheap model (Haiku or opencode, the project chooses)
  selects and compresses the relevant ones into its input; the selection is logged.

Wording rule: what the working agent sees never says "critic", "reviewer", "review stage", "acceptance test"
and the like, and the test wishes are never presented as hidden or as a check on the agent. Words: "test
wishes", "hand in", "findings", "human check".

## Open questions

1. The result path: the agent writes into its task; feeding it to `finish` and back to the agent on `repeat`
   without resending the prompt: to check against each backend's session resume.
2. Visible sessions: the runner gives the session id and chat file; stepping into a live session is the outside software's job.
3. Import/export format: which standard first (GitHub issues, Jira, Beads JSONL).
4. Bugfixes: own workflow, later.
