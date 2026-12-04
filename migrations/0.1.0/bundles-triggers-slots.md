bump: minor
New: echo versions and migrations, the `pr` bundle, echo:pre-pr / echo:post-pr triggers; slots 3 builds on `pr`.
1. `python _echo/echo.py bundle upgrade`. Conflicts: show them to the user.
2. Agents now start tasks with `python _echo/echo.py run pr start <task>` and open PRs with `run pr open`; `run slots pr` and `run slots verify-pr` are gone (use `run pr verify <n>`).
