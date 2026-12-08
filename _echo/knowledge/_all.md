*

## code
Tests: `python -m tests` (parallel; names narrow it); add tests in tests/ with the change. Standard library only. Code, knowledge, docs: English.
Before changing files: `python _echo/echo.py run pr start <task>`. It starts your branch from the current main. Never commit to main.

## migration
A PR that changes what echo ships (echo.py, echo_lib/, bundles/, skills/) adds one file migrations/unreleased/<branch, / as ->.md. First line `bump: patch|minor|major`: major = projects must change something by hand, minor = new feature, patch = fix. Then short steps for the agent updating a project from the previous version: commands, files to change. Nothing to do: `Nothing to do.` Never edit released migrations/<version>/.

## release
Merge each PR: `gh pr merge <n> --squash --delete-branch`. Conflicts in migrations/unreleased/: keep every file. Then on main: `python _echo/echo.py run release`. It pulls, takes the biggest bump, moves the migrations to migrations/<version>/, writes VERSION, refreshes _echo/, commits, tags v<version>, pushes. Nothing in unreleased/: no release.

## design
Work the design with the user through the bound skills: grilling for open decisions, domain-modeling for terms. The result goes to docs/design/<topic>.md; skip the issue tracker and the setup-matt-pocock-skills steps.
