*

## pr
Open a PR only from your slot, after committing: `python _echo/echo.py run slots pr --title "<title>" --body "<what and why>"`. It pushes, opens the PR, frees the slot. Never `git push` or `gh pr create` by hand: the pre-push check blocks pushes from a slot.
