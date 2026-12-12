---
name: echo-hints
description: Use when the user asks to review echo hints or requests — "разбери хинты", "давай разберём, что там по запросам", "review echo hints". Opens a review session over the open hints and requests with the user.
---

# echo hints review session

The user opened this session; it is their consent to change knowledge — but every change still needs
their answer on that specific record. `C` below is `python _echo/client/echo.py catalog`.

1. `C hint list` — open hints and requests. If empty, say so and stop. The full record is
   `_echo/data/catalog/records/<id>.json`.
2. Take one record at a time. Show:
   - id, kind, areas/tags or requested name, full text;
   - where the work behind it lives: `uncommitted` files in the record (find them in later commits:
     `git log --oneline <sha>.. -- <file>`, or read them as they are now); if `uncommitted` is empty, the commit
     itself: `git show --stat <sha>`.
3. Check the hint against that code. Then propose a decision:
   - hint that states a rule, convention or trap → the exact text for `C set <area> [--tag <tag>] "<text>" --ref <id>`.
     Current text: `C prompt --no-count --area <area> --tag <tag>` (reviews do not count in stats). `set` replaces
     the project's whole text of the section, so merge the old text with the new knowledge. Write it as a rule for
     the next agent, not as history. English only; common text plus one tag's text ≤ 200 non-blank lines, lines
     ≤ 500 chars; over that, ask the user to split the area into children (`C area add <area>.<child>`).
   - hint that only reports what was changed ("X now returns Y") → rewrite it into the rule it implies, or reject
     it if no rule follows. Never copy a change report into knowledge.
   - hint that is partly wrong → propose only what the code confirms; reject if nothing is left.
   - hint that the code contradicts, or `prompt` already says → reject.
   - area/tag request → `C area|tag add <name> "<description>" --ref <id>`, or reject. A nested area needs its
     parent; tags do not nest. The description (≤ 50 chars, English) says when an agent should take it.
   - hint about a tag that holds whatever the area → `C set '*' --tag <tag> "<text>"`.
4. Wait for the user: agree, edit, or reject. Never apply without their answer.
5. Apply with `--ref <id>`: that change closes the record as applied; there is no other way to apply one.
   Reject: `C hint resolve <id> rejected "<why>"`. `python _echo/client/echo.py check catalog` must pass.
6. Next record. At the end, list what was applied and rejected, and commit `_echo/` changes.
