bump: minor

New command `python _echo/echo.py status` (`--json`: the same data, `-v`: every commit and link): three blocks,
the units in work (reported by bundles), the branches dev lacks, and what dev has that is not in a version yet,
with what holds each next step. Core reads git alone (branch names from `branches` in `_echo/config.json`, origin's
refs as of the last fetch): a branch is in dev when its head is an ancestor of dev or its files' patch ids are found
in dev commits (squash merges). The answers are cached by commit in `.git/echo-status-cache.json`.

New trigger `echo:status`: a bundle (or the project) binds a reporter script that prints JSON
`{stage, items, holds}`; see docs/design/status.md in the echo source. A failing or slow reporter is one `!` line.

Nothing to do: no bundle binds `echo:status` yet, so "in work" says `no reporter` until one does.
