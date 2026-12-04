*

## pr
Commit, then `python _echo/echo.py run pr open --title "<title>" --body "<what and why>"`. It runs the project's PR checks, pushes, opens the PR. A check fails: do what it says, run `pr open` again. Never `git push` a branch or `gh pr create` by hand: pre-push blocks it.
