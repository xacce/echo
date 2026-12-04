*

## code
Change files only in a reserved slot (a prepared worktree). Start: `python _echo/echo.py run slots reserve <task>`, then work only in the folder it prints. If all slots are taken, stop and tell the user. Commit there, then `python _echo/echo.py run slots pr --title "<title>" --body "<what and why>"`: it pushes, opens the PR and frees the slot. To give up a slot: `run slots release`.
