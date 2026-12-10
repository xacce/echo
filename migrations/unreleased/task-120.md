bump: minor

Bundle `problems` 2, `studio` 7: an echo failure reaches echo. `run problems add --echo` marks a problem as echo's own
(its runner, a pipeline step, a skill, a default; not the project's code); `list --echo` shows only those; Studio marks
them "echo's". `run problems send` shows the echo-marked open problems as one report each (project, echo version, text, task); `--yes` (only after the owner
agreed) opens it on echo's repository with gh (`--repo OWNER/NAME` to change). Nothing leaves the machine otherwise.
New knowledge for every agent: when echo fails, record it as echo's, do not work around it silently.
1. `python _echo/echo.py bundle upgrade`. An existing `problems.db` gets its new columns by itself.
