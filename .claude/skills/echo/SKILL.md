---
name: echo
description: Use at the start of any task in a repo that has `_echo/` — pick the task's tags and areas from `python _echo/echo.py index` and load the matching knowledge with `python _echo/echo.py prompt`. Also use during work to leave a hint or request a new area/tag.
---

# echo

Project knowledge is stored per tag and area. Load it before you work.

## Before the task

1. Run `python _echo/echo.py index`: the project's tags and top-level areas, each with a short description of when it
   is yours. A project may have no areas.
2. Pick every tag that applies and every area the task touches.
3. Run:
   ```
   python _echo/echo.py prompt [--area <area> ...] [--tag <tag> ...]
   ```
4. Areas nest by dots (`server`, `server.net`, `server.net.relay`). `prompt` ends an area with its `children:`;
   if the task touches one, run `prompt` again with its full path (`--area server.net`) and go down as deep as
   the task goes. A child's text does not repeat its parent's.
5. Not sure where something is, or `prompt` did not have it: `python _echo/echo.py search WORD [WORD]`, one or
   two words of the task (`search deploy`, `search money float`); two words narrow it. It prints the matching
   texts of every area and tag, best first, and lists more as `area / tag`: `prompt` gives those in full.
6. Follow what it prints. Say which tags and areas you used.

## During the task

- You learned something the next agent should know:
  `python _echo/echo.py hint add [--area <area>] [--tag <tag>] "<text>"` (any language, any length).
  - A hint is a rule, convention or trap that holds beyond your task: "storage errors are wrapped into
    CalcError, never leak OSError". Write what to do or avoid, and why.
  - Not a hint: a report of what you changed ("load_history now returns []"). The code and commit say that.
  - Nothing new learned, or `prompt` already said it — no hint.
- An area or tag you need does not exist:
  `python _echo/echo.py request area|tag <name> "<why>"`.
- Every hint and request is bound to the current commit (HEAD) plus the list of uncommitted files at that
  moment — that is where the work behind it lives. Use `--sha <sha>` to bind another commit instead.
- Commit `_echo/hints/`, `_echo/history/` and `_echo/hits/` together with your task's changes. Every record is a
  file of its own: branches and worktrees merge into main without conflicts.
- A merge stops on old `_echo/` files (`areas.txt`, `history.jsonl`, `hits.jsonl`, `knowledge/AREA.md`, ...): run
  `python _echo/echo.py layout`, then commit the merge.
- A commit fails with `FAIL checks/...`: a project check rejected it. Fix what it says; do not bypass hooks.

## Never without the user's direct consent

Do not run `set`, `unset`, `new`, `area|tag add|remove|describe`, `hint resolve`, `bundle install|upgrade|remove`,
`trigger add|remove`, and do not edit `_echo/` files by hand. Those change the project's knowledge and rules;
only the user decides. If the user tells you directly to do it, use these commands — the change is live
immediately. `bundle upgrade` may report conflicts (the project changed what a bundle delivered): show them
to the user and rerun with `--keep` or `--take` as they decide.

## Updating echo (when the user asks)

1. `git -C <echo clone> pull`, then `python <echo clone>/echo.py install .` from the repo root.
2. `python _echo/echo.py migrations`: steps from every echo version since the project's last update. Do them
   in order (they may need the user's consent, see above), then `python _echo/echo.py migrations done`.
   Until then the core check fails commits.

## Rules for knowledge text (`set`)

- After a `set`, installed bundles may act on the text: `python _echo/echo.py search knowledge set` tells what
  happens next (for example, runner tasks that compress it) and what to tell the user.
- English only: no cyrillic characters.
- What `prompt` serves for one area and tag (the area's common text plus the tag's text, from every file of
  the area) is at most 200 non-blank lines of at most 500 characters. More is refused: it needs the user's
  decision (split the area into children, or move text to another tag).
- An area may have several files (authors); they are served together. `set`/`unset` change the section's own
  file (`_echo/knowledge/AREA/TAG.md`); `--file NAME.md` writes another one. Files delivered by bundles are not edited.
- An area name is a full dotted path; a child needs its parent area (`area add server` before `server.net`).
- Area/tag description (`add`, `describe`): at most 50 characters, says when an agent should take it.
- `set '*' --tag <tag> "<text>"`: a tag text that applies whatever the task's areas are.

## Usage stats (when the user asks)

Every `prompt` call is logged to `_echo/hits/BRANCH.jsonl` (one file per branch; `stats` reads them all). `python _echo/echo.py stats [--low N]` shows hits per
section, lowest first (`never` = no hits), and requested area/tag pairs that have no text.
