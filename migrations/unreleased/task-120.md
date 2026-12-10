bump: minor

Bundle `problems` 2, `studio` 7, `runner` 12 and `tests` 7: an echo failure reaches echo.
`run problems add --echo` marks a problem as echo's own (its runner, a pipeline step, a skill, a default; not the
project's code); `list --echo` shows only those; Studio marks them "echo's" (dim once sent). The runner records its
own failures that way (a missed cache TTL, a failed `prepare` / `finish` step of a bundle's task type), and so does
`tests` (psutil missing).
`run problems send` previews the echo-marked open problems, one report each (project, echo and bundle versions, python,
OS, text, task; paths and token shapes redacted) with the ids. Only `send --yes IDS` (the ids the owner read; anything
else is refused) opens them with gh on echo's repository: a comment on an open issue of the same title, else a new
issue labelled `from-consumer`. Nothing leaves the machine otherwise. The repository is
`{"problems": {"echo_repo": "OWNER/NAME"}}` in `_echo/config.json` (default `xacce/echo`).
The bundle's `link` (a line in `CLAUDE.md` / `AGENTS.md`) tells every agent: when echo fails, record it as echo's, do
not work around it silently, never send on your own.
1. `python _echo/echo.py bundle upgrade`. An existing `problems.db` gets its new columns by itself.
