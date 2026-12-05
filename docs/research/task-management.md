# Task management for coding agents: BMAD and Beads

Research from 2026-12-05. Two tools with opposite models: BMAD Method keeps tasks as markdown files in the repo, Beads (`bd`) keeps them as a graph in a database.

## BMAD Method: tasks as markdown files

### Hierarchy

Program (optional) > Initiative > Epic > Story / Spike / Bug. A standalone `epic-<slug>/` can live without an initiative; `backlog/` holds tickets with no epic.

Stories are deliberately large: "most epics hold one to three stories". Implementation steps go into the story's build plan and never become tickets of their own.

### Files on disk

Root is `_bmad-output/` by default (`core.active_initiative`).

- Each container has its spec `<type>-<slug>.md`, a `.memlog.md`, run folders (`prd-*`, `ux-*`, `arch-*`), a retrospective and a `tickets/` subfolder.
- `tickets/tickets.toml` lists the children in build order: `[[initiative]]` in a program, `[[epic]]` in an initiative, `[[entry]]` in an epic. A file never mixes kinds. `next_id` at the top holds the next unused id.
- Leaf files: `story-<slug>.md`, `bug-<slug>.md`, `spike-<slug>.md`. Each ticket's build plan is `<type>-<slug>-plan.md` next to it.
- `[[entry]]` keys:
  - core: `id`, `type`, `title`, `description`, `verify`, `covers`, `after`, `hitl`, `risk`, `unknown`, `refine`;
  - checkpoints: `plan_checkpoint`, `done_checkpoint`;
  - optional: `okrs`, `invariants`, `context`, `estimate`, `references`, `notes`.
- Ids are referenced as `<epic id>.<entry id>`, e.g. `2.1`.
- Container frontmatter: `type`, `title`, `parent`, `covers`, `okrs`, `risk`, `sources:`, `companions:`, `refined`. Sections: Requirements (EARS style, `E01-REQ-01`), Invariants (`INV-N`), "Done when", Boundaries, References, Notes.
- A refined story has Description, Requirements, Invariants & Boundaries, a Verification I/O matrix, References, Notes, and `refined: true` in frontmatter.
- Bugs add Reproduction, Cause Hypothesis and `severity` `P0`–`P3`. Spikes add Approach and `Verify:` criteria and default to `hitl: true`.
- Plan frontmatter: `ticket`, `status`, `baseline_revision`, `type`, `route` (`oneshot`/`full`), `risk`, `context`, `assignee`, `blocked_at`, `blocked_reason`, `deferred`, `followup_review_recommended`.

### Status lifecycle

Status lives in the plan file, not in the story.

1. An entry with no files shows as `planned`.
2. Once the PO agent writes the leaf file it is `backlog`, then `draft`, then `ready-for-dev`.
3. `in-progress` → `in-review` → `built`. `blocked` (with `blocked_reason`) is set by `bmad-build-auto` when it halts.
4. Only a human sets `done`, through the PO agent or an orchestrator: "A build never marks its own story done." `dropped` needs confirmation and adds a `Dropped:` note.

A story at `built` already unblocks the stories that depend on it.

### Picking the next item

- `tickets.py next` (`_bmad/method/scripts/tickets.py`, prints JSON) groups tickets into `ready_to_refine`, `ready_to_start`, `in_progress`, `blocked`.
- `/bmad-build` without an argument offers unfinished work first, then the next ready story. `/bmad-build 2.1` builds that story regardless of order.
- Other subcommands: `status`, `trace`, `find`, `body`, `pull`, `mark`, `mirror`, `note`, `add`, `move`.
- No sprints and no sprint-status file: "No time boxes; work moves in dependency build order."

### Dependencies and order

- Order is the position in `tickets.toml`.
- `after` takes a sibling id, `"<epic>.<entry>"` or `"epic-<slug>"`; at epic level `after = [{ epic = 1, needs = "..." }]`.
- `tickets.py status` flags `unpinned_after`, `undeclared_after` and `order_conflict` (dependency on a later item, or a cycle).

### Per-story cycle

1. Epic inception: the PO agent refines the epic and plans its stories; on approval it writes `tickets.toml` and every `story-<slug>.md`. Later stories may stay thin and get refined at pickup.
2. Build in a fresh chat on a clean git tree: `/bmad-build 1.2`. It drafts the plan, asks open questions, implements, self-reviews and commits locally. It never pushes without permission.
3. Review (optional) in a fresh chat: `bmad-code-review` appends findings under `## Code Review` in the plan and never changes `status`.
4. Accept: `/bmad-agent-po mark story 1.2 done`.
5. When the epic is finished: `bmad-retrospective`, then the PO checks "Done when" and closes the epic.

Unattended runs use `bmad-build-auto`, one story per run; it skips `hitl` stories and pauses at the configured checkpoints.

### Roles

- PO (`bmad-agent-po`): writes all tickets and the requirements/invariants, orders stories, marks done or dropped.
- PM (`bmad-agent-pm`): PRDs. UX (`bmad-agent-ux-designer`): UX. Architect (`bmad-agent-architect`): architecture. Analyst (`bmad-agent-analyst`): briefs and business cases.
- Dev (`bmad-agent-dev`): build, review, retrospective.

Each runs in its own fresh chat.

### Context between agents

- "The ticket is the spec": every skill reads the ticket first, so later sessions don't re-read transcripts. Once a story file exists it is the source of truth for builds.
- Story `context:` holds paths (relative to the project root) to UX and architecture docs; the epic's References list them too.
- `tickets.py note` appends a one-line handoff to a later story that hasn't started. The plan's `baseline_revision` feeds review and the retrospective.

### Tracker integration

- Ticket store: Repo (default, "most tested"), GitHub Issues, Jira, Linear, Notion, Trello. Settings in `_bmad/custom/ticketing-store-config.toml`; `publication` is `"at_inception"` (default) or `"on_start"`.
- GitHub: initiative → Milestone, epic → parent issue labeled `epic`, story → sub-issue, `after` → blocked-by, statuses → labels (`done` = Closed).
- Jira (Cloud, via `acli`): epic → Epic, story → Story, Bug, spike → Task labeled `spike`, `after` → Blocks.
- No background sync: the PO agent syncs when run. Markdown files stay the working source; tracker status never makes a build skip planning.

## Beads (`bd`): tasks as a graph in a database

Steve Yegge's distributed graph issue tracker for agents, powered by Dolt. Docs describe bd 1.3.4.

### Data model

- Fields: `id`, `title`, `description`, `type`, `status`, `priority`, `labels`, `created_at`, `updated_at`.
- Types: `bug`, `feature`, `task`, `epic`, `chore` (see `bd types`), plus `gate` and a message type with `--thread`.
- Priorities: `0` Critical, `1` High, `2` Medium, `3` Low, `4` Backlog (`-p 0`).
- Status: `open` → `in_progress` → `closed`; `bd defer` / `bd defer --until` defers.
- IDs are hashes like `bd-a1b2`, built from title, description, creator, creation time and a collision nonce, so two agents or branches never mint the same id. The hash grows on collision and as the database grows.
- Create: `bd create "Fix login bug" -t bug -p 1`, with `--description=`, `-l`, `--json`.

### Dependencies and the ready queue

- `bd dep add <dependent> <blocker>`, or `bd dep A --blocks B`, `--blocked-by`, `--depends-on`.
- Blocking types: `blocks` (default), `parent-child` (a blocked parent blocks its children), `conditional-blocks` (B runs only if A fails), `waits-for` (B waits for all of A's children).
- Non-blocking: `related`, `tracks`, `discovered-from`, `caused-by`, `validates`, `supersedes`; graph links `relates-to`, `duplicates`, `replies-to`.
- `bd ready`: open beads with no open blockers, excluding in progress, blocked, deferred or gated. Filters: `--priority`, `--label`, `--assignee`, `--unassigned`, `--type`, `--sort oldest`. Deferring a parent hides its children unless `--include-deferred`.
- Related: `bd blocked`, `bd dep tree`, `bd graph`, `bd dep cycles`. Cycles are rejected when the edge is added.
- Gates: `bd create --type=gate --await-type=gh:pr|gh:run|timer|bead --await-id=...`, or a `human` gate; `bd gate check` closes those whose condition is met.
- Cross-repo dependencies: `external:<project>:<capability>`.

### Claiming

- `bd update <id> --claim` atomically sets assignee and `in_progress`.
- `bd ready --claim --json` claims the first ready match. `bd assign bd-42 agent-1` sets the assignee.
- `bd close <id> --reason "..."`.

### Storage and sync

- Dolt (version-controlled SQL): cell-level merge, native branching.
- Embedded mode (default): `bd init` → `.beads/embeddeddolt/`, one file-locked writer. Server mode: `bd init --server` → `.beads/dolt/`, many concurrent writers.
- Every write auto-commits to Dolt history. `bd dolt push` / `bd dolt pull` sync through the git remote on `refs/dolt/data`, apart from code branches. A fresh clone runs `bd bootstrap`.
- `.beads/issues.jsonl` is a passive export for viewers, not the database, sync channel or backup; JSONL import can't see deletions.
- Hash ids mean merges never renumber work.
- Issue state isn't committed together with code, so an issue can be closed while its PR is still open; `gh:pr` gates cover that gap.

### Hierarchy

`bd create "Auth System" -t epic`, then `bd create "Design" --parent bd-a3f8e9`. Children get dotted ids: `bd-a3f8e9.1` → `bd-a3f8e9.1.1`. Phases inside an epic are ordered with `blocks` edges, so `bd ready` shows only the first phase.

### Agent instructions

- `bd init` writes or updates `AGENTS.md` (`--skip-agents` / `--stealth` to skip). `bd setup claude|codex|cursor|factory|mux` installs hooks or skills; `bd onboard` prints a snippet.
- Minimal snippet: "Run `bd prime` for workflow context and command guidance." "Use `bd ready`, `bd show <id>`, `bd update <id> --claim`, and `bd close <id>`." "Do not use markdown TODO lists for task tracking."
- `bd prime` prints workflow context and persistent memories. `bd remember "..."` stores a project memory, `bd recall` reads it.
- Agents always pass `--json` and run `bd dolt push` at the end of a session.

### Compaction

"Semantic 'memory decay' summarizes old closed tasks to save context window." Cleanup: `bd prune` / `bd purge` (wisps are ephemeral beads removed by `bd purge`).

### Discovered work

`bd create "Found bug in auth" --description="..." --deps discovered-from:bd-100 --json` links new work to where it was found without blocking anything.

### Multi-agent coordination

- Atomic claims and hash ids stop agents taking the same work or minting the same id.
- Server mode for concurrent writers; `bd serve` / `bd connect` is an experimental HTTP backend.
- Routing (`routing.*`, `bd init --contributor`) decides which repo a new bead goes to; federation shares beads across repos and organizations.
- Gates let one agent wait on another's PR.
- Templates: formulas → protos → molecules (`bd cook`, `bd mol pour`, `bd mol wisp`).

### Why not markdown plans

The docs: agents "lose their memory every time a session ends. Markdown plans rot, TODO comments scatter, and a crashed agent takes its context with it". The dependency graph, "not a human dispatcher", decides what can be worked on next. (Yegge's Medium post was not readable: HTTP 403.)

## What fits echo

echo keeps everything in the repo and `pr start <task>` already makes a branch per task, so the BMAD model is closer: tasks as files in git, checked by echo's hooks. Worth taking from Beads:

1. A `ready` command that computes the next task from dependencies.
2. A `discovered-from` link for work found along the way.
3. `done` is not set by the executor itself, but by the PR merge or a human.

## Sources

- https://docs.bmad-method.org/reference/ticket-tree/
- https://docs.bmad-method.org/plan/set-up-the-ticket-tree/
- https://docs.bmad-method.org/plan/plan-an-epics-stories/
- https://docs.bmad-method.org/start/how-bmad-works/
- https://docs.bmad-method.org/build/build-and-verify/
- https://docs.bmad-method.org/reference/map-your-tracker/
- https://github.com/steveyegge/beads
- https://raw.githubusercontent.com/steveyegge/beads/main/README.md
- https://raw.githubusercontent.com/steveyegge/beads/main/docs/core-concepts/dependencies.md
- https://beads.gascity.com/
- https://steve-yegge.medium.com/introducing-beads-a-coding-agent-memory-system-637d7d92514a
