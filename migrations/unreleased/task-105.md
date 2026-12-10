bump: minor

`python _echo/echo.py status` now shows the release pipeline the bundles report. The `matt-flow` bundle binds an
`echo:status` reporter: the chains merged into dev and not yet in staging (the PR titles from `staging..dev`, with
their chain when the task store knows it) as cards in the "in dev, not in a version" block, and the release task
with its state under the block's `staging:` line. The `tests` bundle binds one too: the tests' actuality at the dev
and staging heads, green / red / stale from the run journal, and the hold the release waits for: `dev tests stale`
or `dev red (N failed)`. With nothing to move into staging the block still says `nothing to release`.

Nothing to do: core and the bundles deliver the reporters. In a project that already has them, run
`python _echo/echo.py bundle upgrade matt-flow tests` (and `python echo.py install .` for echo's own copy).
