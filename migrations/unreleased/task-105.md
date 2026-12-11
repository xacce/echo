bump: minor

`python _echo/echo.py status` now shows the release pipeline the bundles report. The `matt-flow` bundle binds an
`echo:status` reporter: the chains merged into dev and not yet in staging (the first-parent PR titles from
`staging..dev`, with their chain when the task store knows it and the PR link) in the "in dev, not in a version"
block. A reported item that names its commit hangs on that commit's line, so a merge is one line, not a commit line
plus a card. The release task is shown under the block's `staging:` line with its state. The `tests` bundle binds one
too: the tests' actuality at the dev and staging heads, green / red / stale from the run journal, which now carries
the tree's code hash so status compares strings instead of running a diff per run. The release is held by red tests
(`dev red (N failed)`, `N over the limit`); stale stays in the card and holds nothing, since no flow runs every test
at every head. With nothing to move into staging the block still says `nothing to release`.

This is one unit by the owner's call: core's reporter contract plus the two bundles' reporters, the `_echo` copy and
one migration (the exception to "core or one bundle", kept on record here).

Nothing to do by hand: in a project that has the bundles run `python _echo/echo.py bundle upgrade matt-flow tests`;
echo's own copy takes core's `staging` stage with `python echo.py install .`.
