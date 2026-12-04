# Echo: where it is going

Status: implemented (see README); the open questions below are still open.
Related: [triggers-and-checks.md](triggers-and-checks.md).

## Goal

Make work with a codebase more transparent, and give a project rules that everyone understands and that
reach the agent automatically. Rules are kept by script checks, not only by the text of a recommendation.

## The catalog, from the agent's side

The agent does not know about bundles, migrations or where knowledge came from. It thinks from its task:
"I need to write code" → tag `code`. With its tags and areas it asks the catalog and gets the related texts.
One of them, for example, says how to work with git and branches. That text is there because the user
once installed a bundle that delivered it; for the agent it is just project knowledge.

The agent's first job in a task is to judge what it is doing and which tags and areas are its own.
It picks them by short descriptions (below). A project may have no areas at all and still have tags.

The pointer "go to the catalog first" lives in CLAUDE.md / AGENTS.md, which every agent reads.
We rely on the agent most likely following it.

## Areas and tags

Current state: `_echo/areas.txt` and `_echo/tags.txt`, one name per line, no descriptions.

Changes:

- Every area and tag gets a description of at most 50 characters: why an agent would consider it its own.
  Given at creation: `area add NAME "description"`, `tag add NAME "description"`.
- Tags are mostly common across projects (they come from bundles); a project can add its own.
- The list of areas and tags with descriptions goes into echo's own md file. Nobody edits it by hand.

### CLAUDE.md / AGENTS.md stay small

"CLAUDE.md" below always means AGENTS.md as well.
Everything in CLAUDE.md costs tokens for every agent, so echo does not write sections into it.
CLAUDE.md only links to echo's md files.

- `area add/remove` and `tag add/remove` rebuild echo's file right after the change.
- A separate command rebuilds it on demand.
- The core validation script (below) only checks; it never writes.

## Core bundle

The foundation: how tags work and which basic tags exist. First tags:

- `code` (name not final): writing code. The agent takes it only when it actually goes to write code.
- `feature`: implementing a concrete task.

First script, **core validation**: builds echo's areas/tags file from the base again and compares it with
what is on disk. Equal → OK. Different → error that shows what differs. No stored hash: building and
comparing the text is simpler and shows the difference at once. The check fails only if the file was
edited by hand or the base was changed bypassing the commands.

## Bundles

A bundle is a set of files in the echo repo: base prompts, instructions, sometimes Python scripts.

- A bundle can be built from other bundles, so one piece is maintained in one place, not in ten copies.
- Installed when echo is installed (the user is offered a choice) or any time later, through bundle
  management.
- Installing means: writing knowledge into the base, delivering scripts, creating trigger bindings, and so on.
- For the consumer a bundle exists only at install time. After that its content is part of the project,
  same as anything the project or its agents wrote. An agent can write a script and bind it to a trigger
  through echo's commands; it makes no difference where a script came from.
- Bundles are versioned and can be upgraded. So echo remembers which bundle and which version delivered
  each text, script and binding; without that an upgrade cannot know what to replace, add or remove.
  This record is echo's; it is not in the agent's normal context. The agent deals with bundles only when
  the task is about them (install, upgrade, remove).
- If the project changed a text from a bundle and an upgrade wants to replace it, nothing is overwritten
  silently: the difference is shown and the consumer decides.
- Needed tooling: install, upgrade, remove, validate bundles.

Example bundles: core (above), git and branches workflow, verification (script checks).

### Slot pipeline (git and branches)

- N pre-warmed worktrees ("slots") are prepared in advance and hung with scripts. N is set in CLAUDE.md,
  default 3. Creating a worktree per task is too heavy; the slots are created once and reused.
- Any task that changes files starts by reserving a free slot. If all slots are taken, the agent cannot do
  the task and says so: "all worktrees are taken".
- After reserving, a branch is created in the slot from the current main.
- The slot is released automatically, by scripts, when a PR is created successfully.

## Migrations

When echo is installed into a project, migrations run. They are our scripts; they find problems and report
them to the agent.

First, mandatory migration: CLAUDE.md and AGENTS.md into the echo base.

- Walk recursively from the repo root. Do not enter git submodules.
- Nested CLAUDE.md / AGENTS.md (in subfolders): content goes into the base, the files are deleted entirely.
- The root CLAUDE.md / AGENTS.md: to be decided separately. At least the links to echo's files stay there.
- From the migrated content, try to derive areas and tags.
- Exclusions: a list of paths the migration skips (proposal: `_echo/migrate-ignore.txt`, one glob per line).
- Must be built and verified to work.

## Decisions taken while implementing

- Areas and tags: `name description` per line in `areas.txt` / `tags.txt`; old files without descriptions
  still load, the core check reports them.
- Echo's own file is `_echo/index.md`. The link line goes into both root CLAUDE.md and AGENTS.md (created if
  missing). Tag texts for any area live under the pseudo-area `*` (`knowledge/_all.md`).
- Bundle removal rolls back what the bundle delivered and the project did not change; changed items are
  conflicts like on upgrade. A tag still used by the project's own knowledge is kept. Items another installed
  bundle also delivers are kept. A bundle included by another installed bundle cannot be removed.
- Migration of nested CLAUDE.md / AGENTS.md is a report for the agent (`echo.py migrate`): moving text into
  knowledge needs judgement and the user's consent, so the tool does not do it by itself. Files are found via
  `git ls-files` (tracked and untracked, gitignored skipped), which also skips submodules and nested repos.
- Slots live next to the repo, not inside it, so tools that walk the repo do not see copies. Holders are lock
  files in the git common dir (shared by all worktrees, never committed). A dirty free slot is skipped.
  Default branch `task/<task>`. `pr` keeps the slot reserved if the push or `gh` fails.
- Project steps for slots are triggers, not a slot config: `echo:slot-created` (once, when the worktree is
  made), `echo:slot-reserved`, `echo:slot-released`. Scripts run inside the slot with ECHO_SLOT, ECHO_SLOT_PATH,
  ECHO_MAIN_PATH, ECHO_TASK, ECHO_BRANCH. Slots are never deleted: a failed slot-created leaves the slot
  unprepared (a `<n>.ready` marker is missing), it is skipped by `reserve` and prepared again on the next
  `reserve` / `init` / `prepare`. A failed slot-reserved frees the slot; a failed slot-released only warns.
- Git hook stubs call `_echo/echo.py` of the checkout being committed; a checkout without `_echo/` passes.

## Open questions

- Root CLAUDE.md / AGENTS.md: what stays besides the links to echo's files.
- Final name of the "writing code" tag (now `code`).
