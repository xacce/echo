# Tasks and epics: echo's own task tracker and the slot runner

Status: draft from the user's notes of 2026-12-07; nothing is implemented. Open questions at the end.
Background: [../research/long-tasks.md](../research/long-tasks.md), [../research/task-management.md](../research/task-management.md).

## Idea

echo gets its own task tracker. It is the main backend: agents talk only to it, through echo commands.
External trackers (GitHub, Jira, ...) come later as sync and import/export; there can be several at once.
echo controls the whole pipeline: from a task to a merged epic, every step logged.

Two bundles:

- `tasks`: the tracker. Tasks, epics, labels, dependencies, sections, findings, statuses, time, log, search,
  import/export. No agents, no slots.
- slot runner (name not final: `tasks-slots`): runs an epic's tasks in slots with agents. Depends on
  `tasks`, `slots`, `agents`, `tests`.

## Tasks and epics

- A task is the unit of work: one agent, one slot, one branch, one PR.
- An epic is a task that holds tasks. A task may have no epic.
- Id: a number.
- Labels: free, can be added. One label from a fixed set is mandatory: the task's kind (`feature`, later
  `bugfix`, ...). Kinds map to echo tags, so `prompt` gives the agent its knowledge; areas can be attached
  too.
- Dependencies: a task depends on other tasks. Parallel tasks are joined by a task that depends on all of
  them (a merge task).
- Sections, with fixed names:
  - description: what to do; shown to the agent from the start;
  - test wishes: what the test should check; the task's second stage, given after hand-in (below);
  - findings: written by agents while working; live on the epic.
- Agent: backend + model + effort that runs the task, plus a fallback list (another backend when the first
  is out of limits or fails). Uses the `agents` bundle's backends.
- Statuses with timestamps; time is counted per status.
- Search and filters by label, epic, status, anything. Every command has `--json`.

Vocabulary rule: what the task's agent sees never says "critic", "reviewer", "review stage", "acceptance
test" and the like. Words: "test wishes", "hand in", "findings", "human check". Only the human check agent's
own prompt may ask it to be critical.

Framing rule: the test wishes are a stage of the task, not a guard. Nothing in prompts, sections or knowledge
presents them as hidden, secret or a check on the agent. An agent that knows it will be checked starts
fitting the work to the check instead of thinking about the task.

## A task's run

1. The runner picks a ready task (dependencies done), reserves a free slot, starts the task's branch, builds
   the prompt (description + echo knowledge for its labels/areas + selected findings, below) and starts the
   agent in the slot. The entry point is always the runner, never an agent supervising an epic.
2. The agent works on its own until it hands the task in. While working it adds findings with a command.
3. Hand-in: the agent runs the hand-in command. The task moves to the next status and the agent gets the
   second stage: the test wishes.
4. The agent writes the test and runs it (`tests` bundle). The next command checks by script that the
   task's branch has a new or changed test and that it passed on the current commit. No test or not passed:
   the task is not accepted.
5. Human check. On this transition the runner calls a second agent (the project picks its model). Its own
   prompt asks it to be critical of the implementation: concrete fixes, and any architectural or
   compatibility problem it must put on the table. What it writes back to the task's agent reads as a
   person's opinion ("I don't quite like this part, here and here it should go differently"), never as a
   critic's or reviewer's output; those words never reach the task's agent. If it asks for changes, the task
   goes back with these comments and the same agent works on it again. At most 3 rounds, then the task goes
   on.
6. The agent commits its work at every stage.
7. PR: the runner tries `pr open` into the epic branch. `echo:pre-pr` refuses while the task is not in the
   right status; then the project's usual PR blockers (tests, analysis, ...). When the PR is refused, the
   agent gets what is wrong and fixes it, and the runner tries again, until the PR goes through. Merge into
   the epic branch closes the task.

Crash: the agent's process is gone, the task is still in progress. The next prompt for this task says the
previous run stopped unfinished: look at what was done (branch, commits, findings) and continue.

## Findings

- Always stored on the epic, with the task that wrote them.
- When the runner starts a task, a cheap model (Haiku or an opencode model, the project chooses) selects
  and compresses the findings relevant to it; the result is added to the task's prompt. So findings travel
  through the epic.
- The selection is logged (which findings, which result) so the path can be replayed.

## Branches

- The epic has a branch from main. Task branches start from the epic branch; task PRs go into the epic
  branch. The epic goes into main as one PR at the end.
- Tests: the `tests` bundle does not rerun tests on code that already passed. A merge task that joins
  parallel work makes new code, so its tests run; a single task merged into the epic adds nothing new.

## Log and visibility

- Everything is logged: statuses, commands, prompts given, findings, finding selections, agent runs, PRs.
  An API (commands with `--json`) reads it.
- No dashboard for now. Options for later: mirror to GitHub (the runner comments on the epic's issue),
  a relic page, a reports folder (the user does not like it).

## Open questions

1. Storage. Proposal: SQLite in the git common dir (`.git/echo/tasks.db`), shared by the main checkout and
   every slot, never committed, nothing in the working tree. The team sees tasks only through an external
   tracker or export. Alternatives: a committed JSONL export; Dolt like Beads.
2. Who writes the epic, its tasks and their test wishes: the user with a planning agent, approved before
   the runner starts?
3. The `pr` bundle is updated for epics: `pr start` from the epic branch, `pr open` into it, a task's
   status as a pre-PR condition, PRs linked to tasks.
4. The mandatory kind label: the set of kinds, and how bugfix differs (own script, own stages).
5. Who merges task PRs into the epic branch: the runner after checks, or the user.
6. "The same agent" after the human check: resume the same session (keeps its context) or a new session
   of the same backend/model with the comments and the task's state.
7. A limit on PR attempts, and what happens when it is reached (task blocked, user asked).
8. Fallback agents: what counts as "out of limits" for each backend (exit code, output text).
9. Import/export format: which standard to aim at first (GitHub issues + sub-issues, Jira, Beads JSONL).
