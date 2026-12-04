# echo

Project knowledge for coding agents, split by **area** and **tag**.

An agent tags its task with the project's areas and tags and gets back only the matching knowledge.
While working it leaves **hints** and **requests** for new areas/tags; the user reviews them with an agent
and only then do they become knowledge. Every change is journaled and bound to a commit.

Requirements: Python 3.10+, git. No dependencies.

## Install into a project

```
git clone https://github.com/xacce/echo
python echo/echo.py install <path-to-your-repo>
```

This copies into your repo:

- `_echo/` — the tool (`echo.py`, `echo_lib/`) and the project's data;
- `.claude/skills/echo/` and `.claude/skills/echo-hints/` — skills for Claude Code agents;
- adds `_echo/base.json` (the built base) to your `.gitignore`.

Update: `git pull` in the clone, run `install` again. Your data (areas, tags, knowledge, hints, history)
is kept.

Commit everything under `_echo/` and `.claude/skills/echo*` to your repo.

## Set up the project

All commands run from your repo root:

```
python _echo/echo.py area add server          # areas and tags are local to the project
python _echo/echo.py tag add tests
python _echo/echo.py set server "Relay server, authoritative state."            # common text, <= 100 chars
python _echo/echo.py set server --tag tests "Use EditMode tests; no sleeps."     # tag text, <= 500 chars
python _echo/echo.py prompt --area server --tag tests
```

Or tell your agent: "add area X and tag Y, describe them so-and-so" — that is your consent, the change is
live immediately.

## Layout of `_echo/`

| Path | What |
|---|---|
| `areas.txt`, `tags.txt` | one name per line; `!name` = removed |
| `knowledge/*.md` | knowledge files (below) |
| `base.json` | built from knowledge, rebuilt automatically, not committed |
| `hints/*.json` | hints and requests from agents |
| `history.jsonl` | journal of every change, request and decision |
| `hits.jsonl` | usage log of `prompt` (for `stats`) |

Knowledge file format:

```
server                      <- first line: the area
Relay server.               <- text before any header: common description, <= 100 chars
## tests                    <- header: a tag
Use EditMode tests.         <- text of the tag in this area, <= 500 chars
```

English only: cyrillic is rejected in knowledge and dictionaries. Hints may be in any language.

## Commands

| Command | What |
|---|---|
| `prompt --area A [--area ..] [--tag T ..] [--no-count]` | print the knowledge for the task |
| `validate [files]`, `build` | check knowledge files, rebuild the base |
| `new AREA [--tag T ..]` | create `knowledge/AREA.md` |
| `set AREA [--tag T] TEXT [--ref ID]` | replace a common/tag text |
| `unset AREA --tag T [--ref ID]` | remove a tag text |
| `area add\|remove NAME`, `tag add\|remove NAME` | dictionaries; remove also deletes its knowledge |
| `hint add --area A [--tag T] [--sha SHA] TEXT` | agent: leave a hint |
| `request area\|tag NAME REASON [--sha SHA]` | agent: ask for a new area/tag |
| `hint list [--all]`, `hint resolve ID applied\|rejected COMMENT` | review |
| `stats [--low N]` | hits per section, lowest first; requested sections with no text |
| `install REPO` | install into a repo |

Nothing is deleted for real: removed knowledge and every decision stay in `history.jsonl`.

## Workflow

1. Agent starts a task → skill `echo` → `prompt` with the task's areas and tags.
2. During the task it learns a rule or trap → `hint add`; misses an area/tag → `request`.
   A hint stores HEAD and the list of uncommitted files, so the reviewer can find the work behind it.
3. You say "review the hints" ("разбери хинты") → skill `echo-hints`: one record at a time, the agent checks
   it against the code and proposes a `set` / `area add` / `tag add` or a rejection; you decide.
4. `stats` shows which knowledge nobody asks for and what is asked for but missing.

Agents change knowledge only with your direct consent; this is enforced by the skills' text, not by the tool.

## Tests

```
python -m unittest
```
