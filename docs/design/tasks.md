# Tasks, the runner and workflows

Status: design in progress (grilling with the user, 2026-12-07..08); nothing is implemented. Open questions at
the end. Background: [../research/long-tasks.md](../research/long-tasks.md),
[../research/task-management.md](../research/task-management.md).

## Bundles

Three kinds of bundles, each knows only what is below it:

| Bundle | Knows | Does not know |
|---|---|---|
| `tasks` | tasks, dependencies, fields, sections, statuses, findings, hooks, the `tasks` area | who runs tasks and how |
| runner | tasks: their fields (agent, fallback), dependencies, statuses | workflows, slots, git, PRs, skills |
| a workflow (first: Matt's skills + human check) | its own statuses, hooks, prompts, branches and PRs; its dialog produces tasks | the runner |

echo's own task tracker is the main backend: agents work only with it. External trackers (GitHub, Jira, ...)
come later as sync and import/export.

Flow: a dialog through a workflow's skills produces tasks through the `tasks` API; the user tells the runner to
run a task; the runner runs it; the workflow's hook scripts move it through the workflow's statuses.

## `tasks`

- **Task**: id (a number), title, labels, areas, fields, sections, status, findings, log. A task may depend on
  other tasks.
- **Epic**: a task that depends on its tasks. To make an epic, make its tasks with dependencies between them and
  a task that depends on them. No separate parent/child relation.
- **Fields**: free key-value data. A task carries which agent should preferably run it and the fallback agents
  (another backend when the first is out of limits or fails).
- **Sections**: free, name -> text. A section can open at a status: shown by `show` from that status on (this is
  how a workflow gives test wishes after hand-in).
- **Statuses**: extensible. `tasks` ships `open`, `active`, `blocked` (with a reason), `done`, `dropped`;
  bundles add their own statuses, workflows move tasks through them. Every change is timed.
- **Findings**: written by agents with a command, kept with the task that wrote them.
- **Hooks**, on echo triggers: `echo:task-created`, `echo:task-changed`, `echo:finding-added`,
  `echo:task-pre-move` (a failing script refuses the move; its text goes to the agent), `echo:task-moved`.
  Scripts get the task id and the old and new status.
- **Commands**: `python _echo/echo.py run tasks add | show | list | edit | move | dep | label | finding | log |
  export | import`, all with `--json`; `list` filters by labels, status, dependencies, text.
- **Area** `tasks` in the catalog: how to work with the task system, its commands and hooks. "Create a task" ->
  the agent takes this area and uses the API.
- **Storage**: one SQLite database for the repo, `_echo/tasks/tasks.db` in the main checkout, not committed.
  Commands run from a slot find it themselves. Export to JSONL for backup and moving.
- Everything is logged so a task's path can be replayed.

## Runner

- Runs tasks. Given a task, it first runs the tasks it depends on: in dependency order, in parallel when they do
  not depend on each other.
- Starts the task's preferred agent, falls back to the next one when the agent is out of limits or fails.
- Gives the agent the task (what `show` returns at its status). Knowledge and skills from the catalog the agent
  asks for itself.
- Follows the task's statuses to know where it is. Agent sessions are long: no timeout by default (the `agents`
  bundle's 600 s cap is removed, #15).
- Crash: the agent's process is gone and the task has not moved. The runner restarts it; the task's prompt says
  the previous run stopped unfinished: look at what was done and continue.

## First workflow: Matt's skills + human check

- Dialog (grilling, spec) through Matt's skills, rewritten to create tasks through the `tasks` API.
- Its statuses and hook scripts:
  1. The agent works and hands the task in. The task moves on and the agent gets the second stage: the test
     wishes. It writes the test; a script checks that a new or changed test exists and passed on the current
     commit.
  2. **Human check**: a second agent whose own prompt asks it to be critical: concrete fixes, architectural and
     compatibility problems on the table. What it writes back reads as a person's opinion ("I don't quite like
     this, here and here it should go differently"). If it asks for changes, the task goes back with these
     comments to the same session. At most 3 rounds.
  3. The agent commits at every stage.
  4. PR into the epic's branch; when refused, the agent gets what is wrong and fixes it; after 5 refused
     attempts the task is `blocked`.
- Branches: the epic's branch from main, task branches from it, task PRs into it, the epic into main at the end.
  Tests do not rerun on code that already passed.
- Findings of all the epic's tasks: before a task starts, a cheap model (Haiku or opencode, the project chooses)
  selects and compresses the relevant ones into its prompt; the selection is logged.

Wording rule: what the working agent sees never says "critic", "reviewer", "review stage", "acceptance test"
and the like, and the test wishes are never presented as hidden or as a check on the agent. Words: "test
wishes", "hand in", "findings", "human check".

## Open questions

1. How a bundle declares its statuses: names only, or also allowed moves between them.
2. How the runner knows from a status what to do: start or continue the agent, wait (a hook's agent is working,
   e.g. human check), or stop (done, blocked, dropped).
3. Who starts the human check agent: the workflow's hook script (through the `agents` bundle) or the runner.
4. Visible sessions the user can step into: how the runner starts agents so they can be watched.
5. Import/export format: which standard first (GitHub issues, Jira, Beads JSONL).
6. Bugfixes: own workflow, later.
