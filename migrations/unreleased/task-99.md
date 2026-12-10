bump: minor

New command `python _echo/echo.py status` (`--json`: the same data, `-v`: every commit and link): where work stands
on the way chains -> dev -> staging -> version (branch names from `branches` in `_echo/config.json`) and what holds
each next step. Core reads the dev and staging heads at origin's refs as of the last fetch, the commits dev has
that staging lacks, the commits since the last version tag, and migrations/unreleased/ on dev.

New trigger `echo:status`: a bundle (or the project) binds a reporter script that prints JSON
`{stage, items, holds}`; see docs/design/status.md in the echo source. A failing or slow reporter is one `!` line.

Nothing to do: no bundle binds `echo:status` yet, so the chains stage says `no reporter` until one does.
