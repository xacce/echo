# echo

Project knowledge for coding agents, split by **tag** and **area**, plus project rules kept by scripts.

An agent picks its task's tags and areas from `_echo/index.md` and gets back only the matching knowledge.
While working it leaves **hints** and **requests** for new areas/tags; the user reviews them with an agent
and only then do they become knowledge. Every change is journaled and bound to a commit.
Rules that must hold are **checks**: Python scripts bound to **triggers** (git hooks).
Ready-made sets of knowledge, checks and tools come as **bundles**.

Requirements: Python 3.10+, git. No dependencies. `gh` for the `pr` bundle.

## Install into a project

```
git clone https://github.com/xacce/echo
python echo/echo.py install <path-to-your-repo> [--bundle NAME ...]
```

This copies into your repo:

- `_echo/` — the tool (`echo.py`, `echo_lib/`, bundle sources in `bundles/`) and the project's data;
- `.claude/skills/echo/` and `.claude/skills/echo-hints/` — skills for Claude Code agents;
- `_echo/index.md` and one line in `CLAUDE.md` and `AGENTS.md` that links to it (files are created if missing);
- adds `_echo/base.json` (the built base) to your `.gitignore`.

Your data (areas, tags, knowledge, hints, history, checks) is kept on every install.

Commit everything under `_echo/`, `.claude/skills/echo*`, `CLAUDE.md`, `AGENTS.md` to your repo.
Git hooks are local to each clone: after cloning run `python _echo/echo.py trigger install`
(`prompt` warns when they are missing).

Then run `python _echo/echo.py migrate`: it lists what the project must change (nested `CLAUDE.md` /
`AGENTS.md` move into echo knowledge, missing descriptions, ...). Hand the list to your agent.

### Private mode

You alone use echo in a shared repo; the team works as before:

```
python echo/echo.py install <path-to-your-repo> --private [--bundle NAME ...]
```

- `_echo/` is committed as usual (with `_echo/config.json`: `mode: private`); `_echo/.gitattributes` marks its
  files generated, so GitHub folds them in PR diffs.
- The link to `_echo/index.md` goes to `CLAUDE.local.md` (with `@AGENTS.md` first in an `AGENTS.md`-only repo:
  Claude Code skips `AGENTS.md` once `CLAUDE.local.md` exists), the skills to `.claude/skills/echo*`. Both are
  ignored in `.git/info/exclude`, per clone, on every branch; the team's `.gitignore` is not touched.
  `CLAUDE.md` / `AGENTS.md` carry no link, so neither the team's agents nor Codex see echo.
- On top of a shared install, `--private` removes the link from `CLAUDE.md` / `AGENTS.md` (an emptied file is
  deleted) and untracks `.claude/skills/echo*`; commit that.
- `migrate` and the core check leave nested `CLAUDE.md` / `AGENTS.md` alone: they are the team's.
- Each worktree gets its local files from `python _echo/echo.py local`, bound to `git:post-checkout`; slots write
  them on creation. A failing `post-*` hook never fails the git command. On a new clone: `python _echo/echo.py
  local` and `trigger install`.
- `core.hooksPath` on the team's tracked hooks: echo writes no hooks there, install says so; commit checks then
  do not run, and a new worktree needs `python _echo/echo.py local`.
- Team linters, spellcheck or CI that scan the whole tree also see `_echo/` (Python, Markdown): exclude it there
  if they complain.

## Update echo

```
git -C <echo-clone> pull
python <echo-clone>/echo.py install .
python _echo/echo.py migrations          # steps from every version since the last update
python _echo/echo.py migrations done     # after doing them
```

Echo has a version (`VERSION`, copied to `_echo/VERSION`). Every release comes with migrations: short steps
for the agent that updates a project (`migrations/<version>/*.md`). `_echo/migrated` is the version the project
has migrated to; until `migrations done` the `core` check fails commits and `migrate` lists them.
`python _echo/echo.py version` shows both.

## Set up the project

All commands run from your repo root:

```
python _echo/echo.py area add server "Relay server code."     # areas are local to the project
python _echo/echo.py tag add tests "Task writes or fixes tests."  # description <= 50 chars: when it is yours
python _echo/echo.py set server "Relay server, authoritative state."            # common text, <= 100 chars
python _echo/echo.py set server --tag tests "Use EditMode tests; no sleeps."     # tag text, <= 500 chars
python _echo/echo.py set '*' --tag tests "Name tests after the behavior."       # tag text for any area
python _echo/echo.py prompt --area server --tag tests
```

Or tell your agent: "add area X and tag Y, describe them so-and-so" — that is your consent, the change is
live immediately.

## Index: what agents read first

`_echo/index.md` lists every tag and area with its description and says how to call `prompt`. `CLAUDE.md` and
`AGENTS.md` only link to it, so they stay small. `area|tag add|remove|describe` rebuild it; `index` rebuilds it
on demand. Do not edit it by hand: the `core` bundle's check fails the commit when it differs from the base.

## Skills

A skill is a folder `_echo/skills/<name>/` with `SKILL.md` (frontmatter `name`, `description`) and any files
it needs; no size limit. `_echo/skills.txt` binds it to an area and a tag (`NAME AREA TAG`, `*` = any). `prompt`
lists the skills bound to the task's areas and tags, each as its `SKILL.md` path and description; the agent
reads the ones it needs.

```
python _echo/echo.py skill add path/to/tdd                  # copy the folder into the catalog
python _echo/echo.py skill bind tdd --tag code              # any area
python _echo/echo.py skill bind review --area server --tag merge
python _echo/echo.py skill list
```

## Triggers and checks

`_echo/triggers.txt` binds scripts to triggers, one per line: `TRIGGER SCRIPT [ARG ...]` (shell-quoted), the
script path relative to `_echo/`. Triggers are git hooks (`git:pre-commit`, `git:commit-msg`, ...) and echo
events run by echo scripts: `echo:pre-pr` (before `pr open` pushes; a failure stops it) and `echo:post-pr`
(after the PR is opened).

```
python _echo/echo.py trigger add git:pre-commit checks/max_file_lines.py 800
python _echo/echo.py trigger install          # write hook stubs (respects core.hooksPath)
```

A check is any Python script: it runs from the repo root, gets its binding args, then the hook's args and
stdin; exit code 0 is OK, anything else is an error and its output is the message. Each script decides what
to check (staged files, the whole repo, ...). All scripts of a trigger run, then all errors are printed and
the hook fails if there is at least one. A hook you already had is kept as `<hook>.local` and runs first.

## Bundles

A bundle is knowledge, scripts and trigger bindings that echo ships. Once installed, it is ordinary project
content; `_echo/bundles.json` remembers what each bundle delivered so it can be upgraded or removed.

```
python _echo/echo.py bundle list
python _echo/echo.py bundle install slots         # also installs what it includes (core)
python _echo/echo.py bundle upgrade [NAME ...]    # to the versions in _echo/bundles/
python _echo/echo.py bundle remove slots
```

If the project changed something a bundle delivered, `upgrade`/`remove` change nothing and list the
conflicts; rerun with `--keep` (keep the project's version) or `--take` (take the bundle's).

| Bundle | What |
|---|---|
| `core` | tags `code`, `feature`; check: index, links, descriptions, no nested CLAUDE.md / AGENTS.md |
| `pr` | (+core) tags `pr`, `merge`; tasks run on a branch and end with a PR opened by `run pr open` |
| `slots` | (+pr) tasks work in reserved worktree slots; a PR frees the slot |
| `file-limits` | check: a staged source file has at most 800 lines |
| `unity-limits` | (+file-limits) check: a touched Unity assembly (.asmdef) has at most 10000 lines |
| `dotnet-limits` | (+file-limits) check: a touched .csproj has at most 10000 lines |
| `rust-limits` | (+file-limits) check: a touched crate has at most 10000 lines in `src/` |
| `tests` | (+pr) tag `tests`; tests carry speed/load tags, passed runs are not repeated, a PR needs its task's tests passed |
| `tests-dotnet` | (+tests) .NET tests (NUnit, xUnit, MSTest) from C# sources, run with `dotnet test` |
| `agents` | `run agents call|batch`: claude, codex, opencode (or a project script) agents by model and effort, alone or in parallel; session ids and resume for claude |
| `agentic-code-analysis` | (+agents) `run analysis`: profiles (prompt + JSONL schema); scripts split code into units, agents report, a script validates and merges |
| `analysis-gate` | (+agentic-code-analysis, pr) `pr open` refuses while a blocking problem sits on a line the PR changed |
| `tasks` | (+core) tag `tasks`; `run tasks`: tasks with dependencies, fields, sections, extensible statuses, findings, triggers |
| `runner` | (+tasks, agents) `run runner`: one runner per project runs ready tasks with agents, in parallel, for as long as they take |
| `matt-flow` | (+tasks, slots, mattpocock-skills) tag `plan`: a spec becomes a chain of tasks (`run mattflow plan`); each is worked in a slot, gets its test wishes, a PR into the chain's branch and a human check; the chain ends with a PR into main |
| `mattpocock-skills` | [Matt Pocock's skills](https://github.com/mattpocock/skills) (grilling, spec, tickets, TDD, code review, ...) as catalog skills, not bound |

Bundle source: `bundles/<name>/bundle.json` (`name`, `version`, `description`, `includes`, `tags`, `areas`,
`triggers`, `skills`: `[NAME, AREA, TAG]` bindings) and `bundles/<name>/files/{checks,scripts,knowledge,skills}/`
copied into `_echo/`. Bundle knowledge is area `*` only. `bundle validate` checks the sources.

### PR

Through `python _echo/echo.py run pr`:

| Command | What |
|---|---|
| `start TASK [--branch B] [--base BASE]` | start `task/TASK` from the current main or BASE (with `slots`: reserve a slot); a branch already on origin is continued |
| `open --title T [--body B] [--draft] [--base BASE]` | on a task branch: run `echo:pre-pr` checks, push, `gh pr create` into BASE (default: the base given to `start`, else main) with a hidden mark, run `echo:post-pr`; on an open PR only push |
| `verify NUMBER` | for whoever merges: the PR was opened by `open` (its mark matches its branch) |

A branch is pushed only by `open` (`pr_push_guard.py`, pre-push); the main branch, tags and deletions pass.
Knowledge: tag `code` says to start with `pr start`, `pr` how to open a PR, `merge` to run `verify` first.
A project binds its own PR rules to `echo:pre-pr`; their output tells the agent what to fix.

### Slots

N prepared git worktrees next to the repo (`<repo>/../<repo-name>.slots/<n>`), N from `slots` in
`_echo/config.json` (set with `run slots count N`), else a line `echo-slots: N` in the root `CLAUDE.md` / `AGENTS.md` (default 3). `pr start` reserves a slot, `pr open` from a
slot frees it (`echo:post-pr`). Through `python _echo/echo.py run slots`:

| Command | What |
|---|---|
| `init` | create the missing slots |
| `status` | slots and who holds them |
| `reserve TASK [--branch B] [--base BASE]` | take a free slot, start `task/TASK` from the current main or BASE (a branch on origin is continued); fails when all are taken; `pr open` with ECHO_PR_KEEP_SLOT=1 keeps the slot |
| `release [--slot N] [--force]` | free a slot without a PR; the branch stays |
| `count [N]` | print the slot count, or set it in `_echo/config.json` |

Check: a commit inside a slot needs the slot reserved and on its branch (`slot_guard.py`, pre-commit).
Knowledge: tag `code` says to work only in the slot's folder.

### Tests

Every test is classified by tags, which are the test framework's own categories (C#: `[Category("fast")]`).
Speed, exactly one: `fast`, `slow`, `very-slow`. Load, at most one level per resource: `cpu-`, `gpu-`, `disk-`
`low|mid|high`; none means low. `perf`: the test proves performance. `exclusive`: the test runs alone.
A commit with an unclassified test fails (pre-commit).

Through `python _echo/echo.py run tests`:

| Command | What |
|---|---|
| `list [SELECT]` | tests, tags, state on HEAD (`passed`, `failed`, `stale`, `never`, ...), number of runs |
| `run [SELECT] [--force]` | run the selected tests not yet passed on this code; exclusive ones alone, one by one, last |
| `check [SELECT]` | exit 1 unless every selected test is classified and passed on this code |
| `lint [--staged]` | every test is classified |

SELECT: `--tag T` (has all), `--not T` (has none), `--task` (tests in files the branch changed since main).
`echo:pre-pr` runs `check --task`: `pr open` refuses while the task's tests have not passed. A project adds its
own rules the same way, e.g. `trigger add echo:pre-pr scripts/tests.py check --tag fast`.

A test passed on this code when its latest run on a commit that differs from HEAD only in ignored files passed.
Ignored files: `_echo/tests-ignore.txt`, one glob per line; default `*.md` and `_echo/*`. Runs with other
uncommitted changes are not recorded. Runs are kept in `<git-common-dir>/echo-tests/runs.jsonl`: local to the
clone, shared by its worktrees and slots.

Languages come as adapters, `_echo/scripts/test-adapters/NAME.py` (`list` prints the tests with file and tags,
`run IDS REPORT` runs them; contract in `run tests --help`). A project can write its own. `tests-dotnet` reads
the C# sources and runs `dotnet build` + `dotnet test`; the target `.sln`/`.csproj` goes in
`_echo/tests-dotnet.txt` (default: the one in the repo root).

### Tasks

echo's own task system; tag `tasks` and its skill tell agents how to use it. Through `python _echo/echo.py run tasks`
(any read with `--json`):

| Command | What |
|---|---|
| `add TITLE [--type T] [--label L] [--area A] [--dep ID] [--field K=V] [--body TEXT]` | make a draft task, print its id |
| `release ID` | the task and every draft it depends on go to `open`, the runner's pool |
| `show ID` / `list [--status S] [--label L] [--type T] [--text X] [--ready]` | read; `--ready`: open, dependencies done |
| `move ID STATUS [--reason R]` | change the status; only allowed moves (`statuses` lists them) |
| `dep ID ON`, `label`, `area`, `field ID KEY VALUE`, `section ID NAME TEXT [--opens-at S]`, `edit` | change a task |
| `finding ID TEXT`, `log ID`, `export [FILE]`, `import FILE` | findings, history, JSONL |

No epics: a chain of tasks ends with a task that depends on the rest. Statuses `draft`, `open`, `work`, `repeat`,
`blocked`, `done`, `dropped`;
other bundles add theirs in `_echo/scripts/tasks.d/<name>.json`. A section with `--opens-at` shows once the task
reached that status. The database is `_echo/tasks/tasks.db` in the main checkout, not committed; slots use it too.
With `ECHO_TASK_SCOPE=ID` a caller sees and changes only task ID and the tasks it made (plus reads their
dependencies). Triggers: `echo:task-created`, `echo:task-changed`, `echo:finding-added`, `echo:task-pre-move`
(a failure refuses the move), `echo:task-moved`; scripts get `ECHO_TASK_ID` and, for moves, `ECHO_TASK_FROM`,
`ECHO_TASK_TO`.

### Matt's workflow

`matt-flow` adds tag `plan`: grilling, domain-modeling, to-spec and `plan-tasks` lead from an idea to a spec and
then to a chain of draft tasks (`python _echo/echo.py run mattflow plan FILE.json`). Released and run by the
runner: each `work` task in its own slot on `task/<id>` from `chain/<name>`; after hand-in the test wishes, then
commit, tests and a PR into the chain's branch (5 refused PRs: blocked); a `human-check` task reads the work and
may send it back with notes up to 3 rounds, then merges the PR; the last task brings `chain/<name>` to main with
a PR. Findings of the chain reach the next tasks through a cheap model (`mattflow` in `_echo/config.json`:
`findings_agent`, `findings_model`).

### Runner

One runner per project runs the task graph: `python _echo/echo.py run runner start [--threads 8] [--detach]`,
`stop`, `status [--json]`, `log [--task ID]`. It takes `open` tasks whose dependencies are done, calls the task
type's `prepare` script, starts the agent (task fields `agent`, `model`, `effort`, `fallback`), and after the
session calls `finish` and looks at the status. No timeouts; all its state is in the tasks database, so a restart
continues the same sessions. A task moved to `dropped` stops its agent. An agent whose chat has not grown for 30
min (no command running), or whose one command runs over 4 h, is stopped and its session continued; twice in a
row: `blocked`. `status --json` is for outside software: alive or not, the runs with their session ids and chat
files. Events are kept 30 days. Settings: `runner` in `_echo/config.json`; details in `run runner --help`.

## Layout of `_echo/`

| Path | What |
|---|---|
| `areas.txt`, `tags.txt` | `name description` per line; `!name` = removed |
| `index.md` | generated list of tags and areas for agents |
| `knowledge/*.md` | knowledge files (below); `_all.md` holds area `*` |
| `base.json` | built from knowledge, rebuilt automatically, not committed |
| `hints/*.json` | hints and requests from agents |
| `history.jsonl` | journal of every change, request and decision |
| `hits.jsonl` | usage log of `prompt` (for `stats`) |
| `triggers.txt` | trigger bindings |
| `skills/`, `skills.txt` | catalog skills; their bindings to areas and tags |
| `checks/`, `scripts/` | check scripts and tools (`run NAME` runs `scripts/NAME.py`) |
| `bundles/`, `bundles.json` | bundle sources; what installed bundles delivered |
| `migrate-ignore.txt` | globs `migrate` skips |
| `tests-ignore.txt`, `tests-dotnet.txt` | `tests` bundle: changes that do not need a rerun; the .NET test target |
| `analysis.json`, `analysis/profiles/` | `agentic-code-analysis`: what to analyse, with which models; project profiles |
| `VERSION`, `migrations/`, `migrated` | installed echo version, its migrations, the version the project migrated to |

Knowledge file format:

```
server                      <- first line: the area, or * for any area
Relay server.               <- text before any header: common description, <= 100 chars (not for *)
## tests                    <- header: a tag
Use EditMode tests.         <- text of the tag in this area, <= 500 chars
```

English only: cyrillic is rejected in knowledge and dictionaries. Hints may be in any language.

## Commands

| Command | What |
|---|---|
| `prompt [--area A ..] [--tag T ..] [--no-count]` | print the knowledge for the task |
| `validate [files]`, `build` | check knowledge files, rebuild the base |
| `index` | rebuild `index.md`, add the link to `CLAUDE.md` / `AGENTS.md` |
| `migrate` | list what the project must change; exit 1 if anything |
| `version` | installed echo version and the version the project migrated to |
| `migrations [done]` | print the pending echo migrations (exit 1 if any); `done` marks them applied |
| `new AREA [--tag T ..]` | create `knowledge/AREA.md` |
| `set AREA [--tag T] TEXT [--ref ID]` | replace a common/tag text; AREA `*` = any area |
| `unset AREA --tag T [--ref ID]` | remove a tag text |
| `area\|tag add NAME DESC`, `area\|tag describe NAME DESC`, `area\|tag remove NAME` | dictionaries; remove also deletes its knowledge |
| `hint add [--area A] [--tag T] [--sha SHA] TEXT` | agent: leave a hint |
| `request area\|tag NAME REASON [--sha SHA]` | agent: ask for a new area/tag |
| `hint list [--all]`, `hint resolve ID applied\|rejected COMMENT` | review |
| `stats [--low N]` | hits per section, lowest first; requested sections with no text |
| `skill add PATH`, `skill remove NAME`, `skill bind\|unbind NAME [--area A] [--tag T]`, `skill list` | catalog skills |
| `trigger add\|remove TRIGGER SCRIPT [ARG ..]`, `trigger list\|install`, `trigger run TRIGGER [-- ARG ..]` | triggers |
| `bundle list\|validate`, `bundle install\|remove NAME`, `bundle upgrade [NAME ..]` (`--keep`/`--take`) | bundles |
| `run NAME [ARG ..]` | run `_echo/scripts/NAME.py` |
| `install REPO [--private] [--bundle NAME ..]` | install into a repo |
| `local` | private mode: write this worktree's `CLAUDE.local.md` and `.claude/skills/echo*` |

Nothing is deleted for real: removed knowledge and every decision stay in `history.jsonl`.

## Workflow

1. Agent starts a task → reads `_echo/index.md` (linked from `CLAUDE.md` / `AGENTS.md`) → `prompt` with the
   task's tags and areas.
2. During the task it learns a rule or trap → `hint add`; misses an area/tag → `request`.
   A hint stores HEAD and the list of uncommitted files, so the reviewer can find the work behind it.
3. Commits run the project's checks; a failed check blocks the commit with its message.
4. You say "review the hints" ("разбери хинты") → skill `echo-hints`: one record at a time, the agent checks
   it against the code and proposes a `set` / `area add` / `tag add` or a rejection; you decide.
5. `stats` shows which knowledge nobody asks for and what is asked for but missing.

Agents change knowledge only with your direct consent; this is enforced by the skills' text, not by the tool.

## Developing echo

Echo is installed into this repo itself (`_echo/`, bundles `core` and `pr`); agents read `_echo/index.md`
like in any project. Its own rules:

- `checks/echo_source.py` (pre-commit): `VERSION` and `migrations/` are valid; the copy in `_echo/` matches the
  source (else `python echo.py install .`); installed bundles are at the source versions.
- `checks/echo_pr.py` (`echo:pre-pr`): a PR that changes `echo.py`, `echo_lib/`, `bundles/` or `skills/` adds
  `migrations/unreleased/<name>.md` (first line `bump: patch|minor|major`, then steps); a changed bundle has a
  new version; released migrations and `VERSION` change only on release.
- `python _echo/echo.py run release` on main: the biggest bump gives the version, `unreleased/` moves to
  `migrations/<version>/`, commit, tag `v<version>`, push.

Tests: `python -m unittest`.
