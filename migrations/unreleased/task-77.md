bump: minor

Bundle `matt-flow` 14: the task type `human-check` is `owner-check`, and the notes a check sends back live in the
work task's section `owner notes` instead of `human check`. The stage reads the work as the person who will own the
code; no person is involved, and the name now says so. Behaviour is unchanged. This version keeps `human-check` as
an alias, so a check planned before the rename still prepares and finishes until it is retyped; the alias goes away
after 0.13.0 (backlog #259). Bundle `tests` 9:
`runs.jsonl` may hold records of another kind (a newer echo's group costs in the same clone); the reader skips them
instead of failing the run.

1. `python _echo/echo.py run runner stop` (a session that spans the upgrade must not lose its finish).
2. `python _echo/echo.py bundle upgrade`.
3. Retype the open check tasks (cleanup now that the alias runs them):
   `python _echo/echo.py run tasks list --type human-check --status draft --status open --status work --status repeat --status blocked`
   lists them; for each id, `python _echo/echo.py run tasks edit ID --type owner-check`. A title still starting with
   `Human check: ` is data, not part of the type: set it with `python _echo/echo.py run tasks edit ID --title "Owner check: ..."`.
4. `python _echo/echo.py run runner start --detach`.

Notes a work task already has under `human check` stay there; when a check next sends CHANGES, the old section is
removed as the new `owner notes` arrive.
