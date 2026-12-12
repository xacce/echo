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
| a workflow (first: Matt's skills + owner check) | its task types and their scripts, its statuses, prompts, branches and PRs; its dialog builds the graph | the runner |

The generic status view (`tasks_lib/status.py`) has no workflow names baked in: a workflow says how its types read
through its own `tasks.d` — `status_steps` (a type's plain step word), `status_stages` (`work`, `dev`, `staging`),
`status_cards` (the bundle that reports the card instead of this view), `status_work_fields` (the field a check or
tests step names its work by), `status_merge_fields` (the field a root follows to its merge task) and
`status_roles` (a type that opens the PR into dev, a type that merges). The tasks bundle's own `tasks.json` is read
first as the defaults; every workflow file is read after it, so its entry overrides a default of the same key and its
fields are tried before the default ones. The runner's snapshot (`runner_lib/live.py`: runs in flight, the current
wait per task, limits, alive; read only) is the public interface the view uses, and the runner bundle is optional: a
missing or older one changes the card's line, never the tasks store.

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
- **Static and dynamic chains**: the released task heads a chain, it and everything it depends on (from the graph,
  so a dynamic chain's growth counts). Static (the default): the plan is fixed once released; until the root is
  done or dropped, `add` with a dependency on the chain or from a task run on it, and `dep` touching it, are
  refused, and the refusal sends an agent to `finding`. Dynamic (`release ID --dynamic`): such a task starts
  `open`, so the chain does not wait on a draft nobody releases. `run tasks chain ID [static|dynamic]` reads or
  switches the mode; a task run cannot switch it.
- **Spawn on the fly**: `run tasks spawn ID TITLE [...]`, from ID's own run or a script with no scope (a type's
  script), makes a task that depends on ID and takes its place: every task that depended on ID depends on the new
  one, and a chain ID heads is headed by it (the `chains`, `suspended`, `syncs`, `chain_keys` and `joined` rows move);
  a chain ID syncs waits for the new one (its `syncs` row moves).
  It works in a static chain too: the plan does not grow, one step is split. The new task opens at once when ID is in
  a chain going or is not a draft (else a draft); its origin is ID, so ID's run may change it. Membership, suspension and exclusion keys
  follow from the dependency by the usual rules. ID is then finished as usual. First consumer: the merge script
  (`merge-dev`) merges what it can by itself and spawns an agent task for the rest; a `sync` does the same.
- **Suspended chains**: `run tasks chain ID suspend|resume` (ID: the root or any task of the chain) puts a whole
  chain out and back. The runner starts no task, no `repeat` and no reminder of its tasks; a session running
  finishes its current step and its `finish`, then waits. Nothing changes in statuses (no task goes back to draft).
  A task in several chains is held while any of them is suspended. A task that joins a dynamic chain (added with a
  dependency on a member, or by a member's run) is recorded as of the chain, so the suspension holds it too. The
  suspension is a row per chain root, deleted when the root is done or dropped. `release ID --suspended` releases a
  chain already suspended, in one step. `list` and `show` mark the tasks, `run runner status` lists
  the chains, Studio shows a `suspended` tag (read only: resuming is a CLI command), and `run slots status`, which
  asks `run tasks chains --suspended`, shows a slot reserved for TASK `<id>` or `t<id>` as held by a suspended chain (its
  branch and worktree live in the slot, so the slot stays reserved).
- **Priority**: the field `priority`, an integer from -10 to 10, 0 by default, refused on every write otherwise
  (`add --field`, `field`, `release ID --priority N`, `priority` per task or per plan in `mattflow plan`; one rule,
  `priority_problem` in the store). `release --priority N` sets it on every unfinished task of the chain in one
  transaction, replacing a priority set before; 0 removes the field. A `priority` field that is no priority (an old
  value, or imported: import skips the check) counts as 0 and `list`/`show` say so. When a place is free the runner
  first continues sessions and takes `repeat` tasks (finishing started work is cheap and priority does not choose
  among them), then draws a priority level among the ready open tasks with the weight 1.5 ** priority per level, not
  per task (so one urgent task does not fade in a long queue: {p3: 1 task, p0: 30 tasks} gives the p3 task 77% of the
  picks), and takes the lowest id of the level. A higher level wins more often, a lower one still gets taken, nothing
  starves (the weakest level has 1/57 of the strongest), and without priorities nothing changes. It is a chance, not an
  order: a strict order is dependencies. `list` prints `pN`, Studio a tag; the runner needs tasks 9 (it says so and
  stops otherwise).
- **Exclusion keys**: tasks and chains that never run at the same time, by a shared key declared by a task type, a
  task or a chain; a task hands its key over to a task depending on it with the same key, with no gap. The runner
  enforces them in `take()` and the held state is read from the store. See [exclusion.md](exclusion.md).
- **Fields**: free key-value data. A task carries its model: a `tier` (junior, middle or senior; the agent and model
  of each are `tiers` in `_echo/config.json`) or a direct `agent` and `model`, never a mix; `add` and `release` refuse
  a task with neither, except for a type that brings its own model (`own_model` in `tasks.d`). It also carries the
  fallback agents (another backend, each with its own model, when the first is out of limits or fails).
  A tier may name its `effort`. `type_agents` in `_echo/config.json` gives a task type its own agent, model and
  effort (or a tier's name): the runner takes it over the task's tier, below the task's own `agent` and `model`.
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
  registers `owner-check`. Everything a workflow does is types and their scripts.
- **Type script**, called twice:
  - `prepare`, before the agent: gets the context (the task, the tasks it depends on with their sections, fields
    and results, the attempt, whether the session is continued) and returns the agent's input, and optionally the
    agent, model and folder (default: the task's fields, the main checkout), or `wait` with a reason (e.g. all
    slots taken): the task goes back and is asked again later;
  - `finish`, after the session: sees the result and may change any task (move it, add to its sections). A task
    handed in is in `work` with `handed_in` set: a finish checks that, not the status done. A type is a hand-in
    type only when its tasks.d file names it in `"hand_in": [...]`: a finish from before that checks the status
    done would run on a task still in work and the runner would move it to done (silently); a type not named keeps
    the old order (the agent moves it to done, then the finish runs; a restart reruns a finish cut short).
  - A type with no script: the input is the task itself, the agent comes from its fields.
- **Statuses**: `tasks` ships `draft`, `open`, `work`, `repeat`, `blocked` (with a reason), `done`, `dropped`; bundles
  declare more, with the allowed moves between them. No scripts on status moves; the `echo:task-*` hooks stay
  for anything else.
- **Result**: the agent writes its result into its own task (section `result`). On `repeat` the runner
  continues the same session with only the sections set or opened since the last run (checked on claude).
- **Hand-in**: under the runner, the agent's move to done of a hand-in type is a hand-in, not the move: the task
  stays in `work`
  with the hand-in recorded in the store (table `handins`: task, run, time; `show` and `list` say so) and becomes
  done only when its type's `finish` passed. A dependent therefore starts after the finish. A section opening at
  done opens at the hand-in (the finish may send the task back to read it). Without a run (a person, a script) a
  move to done is the move, as before.

## Runner

One runner per project (bundle `runner`), many threads: `run runner start [--threads 8]`. A second start does
not run; it prints the status of the running one. It knows tasks, statuses, type scripts and agents; nothing of
slots, git or PRs.

- **Pool**: `open` tasks whose dependencies are `done`. A thread takes one (moves it to `work`, a short write;
  with several runners one day, whoever moves first gets it).
- For a task: calls its type's `prepare`, starts the agent (preferred, then fallback when out of limits or
  failing) with the input, `ECHO_TASK_SCOPE=<id>` and `ECHO_TASK_RUN=<run>`, keeps the run in the database. When
  the session ends: calls `finish`, then looks at the task's status for what to do next.
- **Done only after finish** (incident 2026-12-10: a stop interrupted a chain-end task, its opencode process
  survived the kill and moved the task to done; finish, which started only on a process exit the runner saw, never
  ran; the merge after it found no PR). The agent of the task's open run moving it to done records a hand-in
  (pre-move triggers judge it as the move to done, once: the runner's move after the finish skips them; `task-moved`
  fires on the real move). The runner sees it, ends the
  session (the agent is stopped `handin_seconds`, 60, after the hand-in when it has not ended), runs the type's
  `finish`; a finish that passes and leaves the task in work: the runner moves it to done (`done` in its log); a
  failing one blocks it (never done on a finish that did not pass) and records a problem (echo's when the type
  is a bundle's); a finish that moved the task itself decided
  (back to the agent, blocked: any move settles the hand-in). An agent exiting non-zero after its hand-in is no
  failure (no fallback, no retry).
- **A run that is over changes nothing**: the store refuses every change (moves, sections, fields, new tasks) from
  a process carrying `ECHO_TASK_RUN` of a run that has ended, so an agent that outlived the runner's stop or kill
  cannot move its task. The runner itself, type scripts and people carry no run.
- **Stop**: the agents are killed by their process tree and by their session (every process whose command line
  gives the session id to a session flag, `--resume ID`, `--session-id ID` or `--session ID`: opencode's launcher on
  Windows leaves the tree; a shell or an editor with the session's transcript path is not the session's); the
  running `finish` scripts are waited for. The session id is only on the command line when the runner put it there
  (claude, opencode): codex picks its own, so a codex process outside the tree is not found. The lookup is psutil,
  or without it a PowerShell CIM query (Windows, seconds) or `ps`: it runs in a thread of its own, the loop does not
  wait for it, but a resume of the same session (a start after a crash, a stuck agent's next try) does: the lookup
  would find the resumed agent and kill it.
- A handed-in task whose runs are all gone (pruned after `log_days`) when the runner starts is blocked: no finish
  runs without its run.
- `repeat`: continues the same session (by its id) with what was added to the task as a new message; a new
  session with the task when the old one cannot continue.
- **Long tasks**: no timeout (the `agents` bundle's 600 s cap is removed, #15); 20-hour tasks are normal. All
  state is in the database, not in the runner's memory: after a crash or a restart the runner finds its
  unfinished runs (kills what is left of their agents by session, ends them first so they change nothing) and
  continues the same sessions; reruns a `finish` left `running`; runs the finish of every hand-in that has none
  running (cut short by the stop before its finish started) instead of resuming its session.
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
- `ECHO_TASK_SCOPE=<id>` (`ECHO_TASK` is taken by slots): `tasks` commands read that task, what it depends on,
  the tasks those made in turn, and any backlog item (`show`, `list --backlog`); `list` and `export` show only
  what the run works with. They change only that task and the tasks it made. `run tasks status` is the exception
  the other way: it is the person's whole picture (read only, no scope), and a task run may not ask for it; core
  runs it through the `echo:status` trigger, for the person.

## First workflow: Matt's skills + owner check (bundle `matt-flow`)

- Area `tasks.plan` (a child of the tasks bundle's area `tasks`) with grilling, domain-modeling, to-spec and
  plan-tasks bound. plan-tasks (Matt's to-tickets rewritten) slices the spec into vertical slices with `after` edges and test wishes, shows them to the user, then
  `run mattflow plan FILE.json` makes the chain: per slice a `work` task, an `owner-check` task depending on it and
  a `tests` task depending on the check; a slice with `after` depends on those slices' tests tasks; a `chain-end`
  task depends on every tests task; a
  `merge-dev` task depends on the chain-end task.
  All drafts; the user's word releases the chain.
- Branches: `chain/<name>` from main; each work task on `task/<id>` from it, in a slot that stays reserved until
  the work is accepted (so `repeat` continues the same session in the same folder).
- `work`: prepare reserves the slot (all taken: wait) and gives the task, the folder and the chain's findings a
  cheap model picked for it (logged in the field `findings_selected`). finish on `done`: the test wishes (a
  section opening at `done`) go back to the same session; then uncommitted changes, the tests (`tests check
  --task` with the tests bundle) and `pr open` into the chain's branch; what fails goes back to the session; 5
  refused PRs: `blocked`.
- `owner-check`: the agent reads the work and writes `opinion`: OK or CHANGES with notes in the first person.
- `tests` (after the check, matt-flow 39): the chain's branch is merged into the work's (matt-flow 40: tasks merged
  into the chain since; the merge rules resolve what they can, a conflict left goes back under way), then the tests
  run; the work gets one answer, section `answer`: the check's notes (CHANGES, at most 3 rounds) and the conflicts or
  what the tests found; the chain moved during the tests: they run again; the work task repeats, the check and the tests reopen.
  Nothing to change and green: the work PR is merged into the chain's branch and the slot freed.
- `chain-end`: a slot on the chain's branch; the agent makes everything work together; then the PR into the dev
  branch, same retries.
- `merge-dev`: a script merges the dev branch into the chain and resolves what its rules can (`mattflow.merge` in
  _echo/config.json: union, version, regenerate); what is left goes to an agent task it spawns in its place, the
  tier by the files left (`tiers`, `default`, `escalate_hunks`); no person involved (docs/design/release-flow.md).
- `sync`: the same script merges dev into the chain's branch and its tasks' branches by those rules, commits and
  refreshes the echo copy; all merged, no agent; else an agent sync task it spawns takes the folders as they are.
- The merge rail (matt-flow): a type that merges gives the rail one callback, what it merges into which folder;
  the rail settles it by the rules, ends the task without an agent when nothing is left, else (or when its finish
  sends it back) spawns an agent task of the same type with every field, the notes and a `merge plan`. Tasks that
  name the merge follow its `resolved_by`. merge-dev and sync ride it.

Wording rule: what the working agent sees never says "critic", "reviewer", "review stage", "acceptance test"
and the like, and the test wishes are never presented as hidden or as a check on the agent. Words: "test
wishes", "hand in", "findings", "owner check".

## Open questions

1. The result path: the agent writes into its task; feeding it to `finish` and back to the agent on `repeat`
   without resending the prompt: to check against each backend's session resume.
2. Visible sessions: the runner gives the session id and chat file; stepping into a live session is the outside software's job.
3. Import/export format: which standard first (GitHub issues, Jira, Beads JSONL).
4. Bugfixes: own workflow, later.
