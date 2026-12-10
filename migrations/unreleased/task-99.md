bump: minor

New command `python _echo/echo.py status` (`--json`: the same data, `-v`: the units' links): three blocks, the
units in work (reported by bundles), the branches done and not in dev (local and origin's with commits dev lacks),
and dev's commits since the last version tag with the next version and the unreleased migrations, each with what
holds its next step. Core reads git alone: branch names from `branches` in `_echo/config.json`, origin's refs as
of the last fetch.

New trigger `echo:status`: a bundle (or the project) binds a reporter script that prints JSON
`{stage, items, holds}`, `stage` being `work` or `dev`; see docs/design/status.md in the echo source. A failing or
slow reporter is one `!` line.

Nothing to do: no bundle binds `echo:status` yet, so "in work" says `no reporter` until one does.
