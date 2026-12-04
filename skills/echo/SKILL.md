---
name: echo
description: Use at the start of any implementation task in a repo that has `_echo/` — tag the task with the project's areas and tags and load the matching knowledge with `python _echo/echo.py prompt`. Also use during work to leave a hint or request a new area/tag.
---

# echo

Project knowledge is stored per area, split by tag. Load it before you work.

## Before the task

1. Read `_echo/areas.txt` and `_echo/tags.txt`. Lines starting with `!` are removed; ignore them.
2. Pick every area the task touches and every tag that applies.
3. Run:
   ```
   python _echo/echo.py prompt --area <area> [--area <area> ...] [--tag <tag> ...]
   ```
4. Follow what it prints. Say which areas and tags you used.

## During the task

- You learned something the next agent should know:
  `python _echo/echo.py hint add --area <area> [--tag <tag>] "<text>"` (any language, any length).
  - A hint is a rule, convention or trap that holds beyond your task: "storage errors are wrapped into
    CalcError, never leak OSError". Write what to do or avoid, and why.
  - Not a hint: a report of what you changed ("load_history now returns []"). The code and commit say that.
  - Nothing new learned, or `prompt` already said it — no hint.
- An area or tag you need does not exist:
  `python _echo/echo.py request area|tag <name> "<why>"`.
- Every hint and request is bound to the current commit (HEAD) plus the list of uncommitted files at that
  moment — that is where the work behind it lives. Use `--sha <sha>` to bind another commit instead.
- Commit `_echo/hints/`, `_echo/history.jsonl` and `_echo/hits.jsonl` together with your task's changes.

## Never without the user's direct consent

Do not run `set`, `unset`, `new`, `area add|remove`, `tag add|remove`, `hint resolve`, and do not edit
`_echo/` files by hand. Those change the project's knowledge; only the user decides. If the user tells you
directly to add or describe areas/tags, do it with these commands — the change is live immediately.

## Rules for knowledge text (`set`)

- English only: no cyrillic characters.
- Common area description: at most 100 characters. Text of one tag in one area: at most 500 characters.

## Usage stats (when the user asks)

Every `prompt` call is logged to `_echo/hits.jsonl`. `python _echo/echo.py stats [--low N]` shows hits per
section, lowest first (`never` = no hits), and requested area/tag pairs that have no text.
