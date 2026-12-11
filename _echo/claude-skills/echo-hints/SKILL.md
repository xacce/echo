---
name: echo-hints
description: Use when the user asks to review echo hints or requests — "разбери хинты", "давай разберём, что там по запросам", "review echo hints". Opens a review session over `_echo/hints/` with the user.
---

# echo hints review session

The user opened this session; it is their consent to change knowledge — but every change still needs
their answer on that specific record.

1. `python _echo/echo.py hint list` — open hints and requests. If empty, say so and stop.
   The list cuts long text (`...`); the full record is `_echo/hints/<id>.json`.
2. Take one record at a time. Show:
   - id, kind, areas/tags or requested name, full text;
   - where the work behind it lives: `uncommitted` files in the record (the work was not committed when the
     hint was written — find those files in later commits: `git log --oneline <sha>.. -- <file>`, or read
     them as they are now); if `uncommitted` is empty, the commit itself: `git show --stat <sha>`.
3. Check the hint against that code. Then propose a decision:
   - hint that states a rule, convention or trap → the exact text for
     `python _echo/echo.py set <area> [--tag <tag>] "<text>" --ref <id>`.
     Current text: `python _echo/echo.py prompt --no-count --area <area> --tag <tag>` (`--no-count`: reviews
     must not count in usage stats). `set` replaces the whole text, so
     merge the old text with the new knowledge. Write it as a rule for the next agent, not as history.
     English only, no cyrillic; common text plus one tag's text ≤ 200 non-blank lines, lines ≤ 500 chars;
     over that, ask the user to split the area into children (`area add <area>.<child>`) or the text.
     Areas are full dotted paths (`server.net`); a nested area's text does not repeat its parent's.
   - hint that only reports what was changed ("X now returns Y") → rewrite it into the rule it implies, or
     reject it if no rule follows. Never copy a change report into knowledge.
   - hint that is partly wrong → propose only what the code confirms; reject if nothing is left.
   - hint that the code contradicts, or `prompt` already says → reject.
   - area/tag request → `python _echo/echo.py area|tag add <name> "<description>" --ref <id>`, or reject.
     A nested area (`parent.child`) needs its parent; tags do not nest.
     The description (≤ 50 chars, English) says when an agent should take this area/tag.
   - hint about a tag that holds whatever the area → `set '*' --tag <tag> "<text>"` (tag texts only).
4. Wait for the user: agree, edit, or reject. Never apply without their answer.
5. Apply with `--ref <id>` (`set ... --ref <id>`, `area|tag add ... --ref <id>`): that change closes the record as
   applied; there is no other way to apply one. Reject: `python _echo/echo.py hint resolve <id> rejected "<why>"`.
   If `python _echo/echo.py run compress --help` works (bundle `compress`), apply an accepted hint with
   `python _echo/echo.py run compress hint <id> --area <area> [--tag <tag>] [--text "<whole new text>"]`
   instead of `set`: the runner compresses the text with a cheap model and `set`s it with `--ref`, which
   applies the hint. Without `--text` the hint joins the current text; `--text` may be in any language.
   Every command prints what it did; `python _echo/echo.py validate` must print nothing.
6. Next record. At the end, list what was applied and rejected, and commit `_echo/` changes.

Nothing is ever deleted: records stay in `_echo/hints/`, every step is in `_echo/history/` (one file per event).
