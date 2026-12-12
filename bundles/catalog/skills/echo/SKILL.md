---
name: echo
description: Use at the start of any task in a repo that has `_echo/` — pick the task's tags and areas from the echo index and load the matching knowledge with `python _echo/client/echo.py catalog prompt`. Also use during work to leave a hint or request a new area/tag.
---

# echo

Project knowledge is stored per tag and area. Load it before you work. `C` below is
`python _echo/client/echo.py catalog`.

## Before the task

1. The index (the project's tags and top-level areas, each with when it is yours) is printed into your session
   when it starts; `C index` prints it again. A project may have no areas.
2. Pick every tag that applies and every area the task touches.
3. Run `C prompt [--area <area> ...] [--tag <tag> ...]`.
4. Areas nest by dots (`server`, `server.net`, `server.net.relay`). `prompt` ends an area with its `children:`;
   if the task touches one, run `prompt` again with its full path (`--area server.net`) and go down as deep as
   the task goes. A child's text does not repeat its parent's.
5. Not sure where something is, or `prompt` did not have it: `C search WORD [WORD]`, one or two words of the
   task (`search deploy`, `search money float`); two words narrow it. It prints the matching texts of every area
   and tag, best first, and lists more as `area / tag`: `prompt` gives those in full.
6. Follow what it prints. Say which tags and areas you used.

## During the task

- You learned something the next agent should know: `C hint add [--area <area>] [--tag <tag>] "<text>"` (any
  language, any length).
  - A hint is a rule, convention or trap that holds beyond your task: "storage errors are wrapped into
    CalcError, never leak OSError". Write what to do or avoid, and why.
  - Not a hint: a report of what you changed ("load_history now returns []"). The code and commit say that.
  - Nothing new learned, or `prompt` already said it — no hint.
- An area or tag you need does not exist: `C request area|tag <name> "<why>"`.
- Every hint and request is bound to the current commit (HEAD) plus the files not committed at that moment —
  that is where the work behind it lives. `--sha <sha>` binds another commit.
- Commit `_echo/data/` together with your task's changes: every record is a file of its own, branches merge
  without conflicts.
- A commit refused by a check: fix what it says; never bypass hooks.

## Never without the user's direct consent

`set`, `unset`, `area|tag add|describe|remove`, `hint resolve`, and any edit of `_echo/local/`: they change the
project's knowledge and rules; only the user decides. A commit of an agent that changes `_echo/local/knowledge`,
`areas`, `tags` or `catalog-skills` is refused: propose a hint.

## Rules for knowledge text (`set`)

- English only: no cyrillic characters.
- What `prompt` serves for one area and tag (the area's common text plus the tag's text, from every unit) is at
  most `max_lines` (200) non-blank lines of at most `max_width` (500) characters. More is refused: it needs the
  user's decision (children of the area, another tag).
- `set`/`unset` change the section's own file (`_echo/local/knowledge/<area>/<tag>.md`); `--file NAME.md`
  another one. Knowledge of bundles is not edited in the project.
- An area name is a full dotted path; a child needs its parent area (`area add server` before `server.net`).
- Area/tag description: at most 50 characters, says when an agent should take it.
- `set '*' --tag <tag> "<text>"`: a tag text that applies whatever the task's areas are.

## Usage stats (when the user asks)

Every `prompt` and `search` is logged in `_echo/data/catalog/hits/<branch>.jsonl`. `C stats [--low N]` shows hits
per section, lowest first, and asked-for area/tag pairs that have no text.
