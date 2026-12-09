bump: minor

Knowledge works the same in worktrees, slots and main, and branches merge without conflicts on `_echo/` (GitHub
too: no merge driver). Every record is a file of its own: `_echo/areas/NAME.json`, `_echo/tags/NAME.json`,
`_echo/knowledge/AREA/TAG.md` (`_common.md`, area `*` in `_all/`), `_echo/search/AREA/TAG.json`,
`_echo/bindings/`, `_echo/history/` (one event per file), `_echo/hits/BRANCH.jsonl` (each branch its own usage log).
`_echo/index.md` is gone: `python _echo/echo.py index` prints the index, CLAUDE.md / AGENTS.md link to the command.
`.gitattributes` no longer sets `merge=union`.

    python _echo/echo.py bundle upgrade
    python _echo/echo.py layout

`layout` moves the old files (`areas.txt`, `tags.txt`, `skills.txt`, `history.jsonl`, `hits.jsonl`, `index.md`,
`search/keys.json`, `knowledge/AREA.md`) into the new ones and stages it; commit it.

A branch made before the upgrade (a long slot, an open PR): merge main into it; when git stops on the old files, run
`python _echo/echo.py layout` (it takes each side's changes against the merge base), fix the sections it lists with
conflict markers if any, then commit the merge.
