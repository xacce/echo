bump: minor

Bundles `problems` 2, `studio` 7, `runner` 12, `tests` 7: an echo failure reaches echo.
`run problems add --echo [--kind K]` marks a problem as echo's own (its runner, a pipeline step, a skill, a default;
not the project's code); `list --echo` shows only those; Studio marks them "echo's" (dim once sent). The runner and
`tests` record their own failures that way (a missed cache TTL, a failed `prepare` / `finish` step of a bundle's task
type, psutil missing). These marks are automatic and can be wrong (a down network is the environment's): the text
carries the error's first line, the owner reads it in the preview.
`run problems send` previews one report per open echo problem with its ids (project name, echo and bundle versions,
python, OS, text, task; own folders, home and token shapes redacted, other paths and the project name go as they are).
Only `send --yes IDS` (the ids read; from the owner's terminal, an agent needs `ECHO_OWNER=1`, set only when the
owner said so) opens them with gh: a comment on an open issue titled by the same kind, else a new issue labelled
`from-consumer`. The repository: `{"problems": {"echo_repo": "OWNER/NAME"}}` in `_echo/config.json` (default
`xacce/echo`). The bundle's `link` (a line in `CLAUDE.md` / `AGENTS.md`) tells every agent: record echo's failures as
echo's, never work around them silently, never send on your own.
1. `python _echo/echo.py bundle upgrade`. An existing `problems.db` gets its new columns by itself.
