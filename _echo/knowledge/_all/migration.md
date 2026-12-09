*

## migration
A PR that changes what echo ships (echo.py, echo_lib/, bundles/, skills/) adds one file migrations/unreleased/<branch, / as ->.md. First line `bump: patch|minor|major`: major = projects must change something by hand, minor = new feature, patch = fix. Then short steps for the agent updating a project from the previous version: commands, files to change. Nothing to do: `Nothing to do.` Never edit released migrations/<version>/.
