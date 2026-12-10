*

## release
Merge each PR: `gh pr merge <n> --squash --delete-branch`. Conflicts in migrations/unreleased/: keep every file. Then on main: `python _echo/echo.py run release`. It pulls, takes the biggest bump, moves the migrations to migrations/<version>/, writes VERSION, refreshes _echo/, commits, tags v<version>, pushes. Nothing in unreleased/: no release. Until the release step exists, merge dev into main first when they differ.
