# echo

Project knowledge for coding agents, split by **tag** and **area**, plus project rules kept by scripts.

An agent picks its task's tags and areas from `_echo/index.md` and gets back only the matching knowledge.
While working it leaves **hints** and **requests** for new areas/tags; the user reviews them with an agent
and only then do they become knowledge. Every change is journaled and bound to a commit.
Rules that must hold are **checks**: Python scripts bound to **triggers** (git hooks).
Ready-made sets of knowledge, checks and tools come as **bundles**.

Requirements: Python 3.10+, git. No dependencies. `gh` for the `slots` bundle's PRs.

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

Update: `git pull` in the clone, run `install` again, then `python _echo/echo.py bundle upgrade`.
Your data (areas, tags, knowledge, hints, history, checks) is kept.

Commit everything under `_echo/`, `.claude/skills/echo*`, `CLAUDE.md`, `AGENTS.md` to your repo.
Git hooks are local to each clone: after cloning run `python _echo/echo.py trigger install`
(`prompt` warns when they are missing).

Then run `python _echo/echo.py migrate`: it lists what the project must change (nested `CLAUDE.md` /
`AGENTS.md` move into echo knowledge, missing descriptions, ...). Hand the list to your agent.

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

## Triggers and checks

`_echo/triggers.txt` binds scripts to triggers, one per line: `TRIGGER SCRIPT [ARG ...]` (shell-quoted), the
script path relative to `_echo/`. Triggers are git hooks: `git:pre-commit`, `git:commit-msg`, ...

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
| `slots` | (+core) tags `pr`, `merge`; tasks that change files work in reserved worktree slots and end with a PR |
| `file-limits` | check: a staged source file has at most 800 lines |
| `unity-limits` | (+file-limits) check: a touched Unity assembly (.asmdef) has at most 10000 lines |
| `dotnet-limits` | (+file-limits) check: a touched .csproj has at most 10000 lines |
| `rust-limits` | (+file-limits) check: a touched crate has at most 10000 lines in `src/` |

Bundle source: `bundles/<name>/bundle.json` (`name`, `version`, `description`, `includes`, `tags`, `areas`,
`triggers`) and `bundles/<name>/files/{checks,scripts,knowledge}/` copied into `_echo/`. Bundle knowledge is
area `*` only. `bundle validate` checks the sources.

### Slots

N prepared git worktrees next to the repo (`<repo>/../<repo-name>.slots/<n>`), N from a line
`echo-slots: N` in the root `CLAUDE.md` / `AGENTS.md` (default 3). Through `python _echo/echo.py run slots`:

| Command | What |
|---|---|
| `init` | create the missing slots |
| `status` | slots and who holds them |
| `reserve TASK [--branch B]` | take a free slot, start `task/TASK` from the current main; fails when all are taken |
| `pr --title T [--body B] [--draft]` | inside a slot: push, `gh pr create` with a hidden slots mark, on success free the slot |
| `release [--slot N] [--force]` | free a slot without a PR; the branch stays |
| `verify-pr NUMBER` | for whoever merges: the PR was opened by `pr` (its mark matches its branch) |

Checks: a commit inside a slot needs the slot reserved and on its branch (`slot_guard.py`, pre-commit);
a push from a slot passes only when `pr` makes it (`slot_push_guard.py`, pre-push), so a PR cannot be opened
from a slot by hand. Knowledge: tag `code` says how to work in a slot, `pr` how to open a PR, `merge` to run
`verify-pr` before merging.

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
| `checks/`, `scripts/` | check scripts and tools (`run NAME` runs `scripts/NAME.py`) |
| `bundles/`, `bundles.json` | bundle sources; what installed bundles delivered |
| `migrate-ignore.txt` | globs `migrate` skips |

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
| `new AREA [--tag T ..]` | create `knowledge/AREA.md` |
| `set AREA [--tag T] TEXT [--ref ID]` | replace a common/tag text; AREA `*` = any area |
| `unset AREA --tag T [--ref ID]` | remove a tag text |
| `area\|tag add NAME DESC`, `area\|tag describe NAME DESC`, `area\|tag remove NAME` | dictionaries; remove also deletes its knowledge |
| `hint add [--area A] [--tag T] [--sha SHA] TEXT` | agent: leave a hint |
| `request area\|tag NAME REASON [--sha SHA]` | agent: ask for a new area/tag |
| `hint list [--all]`, `hint resolve ID applied\|rejected COMMENT` | review |
| `stats [--low N]` | hits per section, lowest first; requested sections with no text |
| `trigger add\|remove TRIGGER SCRIPT [ARG ..]`, `trigger list\|install`, `trigger run TRIGGER [-- ARG ..]` | triggers |
| `bundle list\|validate`, `bundle install\|remove NAME`, `bundle upgrade [NAME ..]` (`--keep`/`--take`) | bundles |
| `run NAME [ARG ..]` | run `_echo/scripts/NAME.py` |
| `install REPO [--bundle NAME ..]` | install into a repo |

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

## Tests

```
python -m unittest
```
