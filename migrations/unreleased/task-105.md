bump: minor

`python _echo/echo.py status` now shows the release pipeline the bundles report. matt-flow binds an `echo:status`
reporter: the first-parent merges of `staging..dev` (squash PR titles and real merge commits), with their chain and
PR link, in "in dev, not in a version". An item that names its commit hangs on that line, so a merge is one line.
The release task is under the block's `staging:` line with its state. tests binds one too: the tests at the dev and
staging heads, green / red / stale from the journal, whose lines now carry the tree's code hash (no diff per run).
Red holds the release (`dev red (N failed)`, `N over the limit`); stale stays in the card and holds nothing (no flow
runs every test at every head), and a run on another branch never clears a red at dev. With nothing to move into
staging: `nothing to release`.

This is one unit by the owner's call: core's reporter contract plus the two bundles, the `_echo` copy and one
migration (the exception to "core or one bundle", on record here).

Nothing to do by hand: in a project, refresh the copy first (`python <echo-clone>/echo.py install .`, which delivers
core's `staging` stage), then `python _echo/echo.py bundle upgrade matt-flow tests`. The order is the rule:
`bundle upgrade` reads the project's own `_echo/bundles/`, so it does nothing before the refresh; the reverse (new
bundles on an old core) is the loud one. In echo's own repo: `python echo.py install .`, then `bundle upgrade`.
