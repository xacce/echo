bump: minor

Bundle `matt-flow` 18: the release. A person makes it, `python _echo/echo.py run tasks add "Release" --type release`
(tier senior unless one is named), and releases it with `run tasks release ID`; one at a time. Its agent works in a
slot on the dev branch (dev checked out in a folder that is not a slot, e.g. yours: it waits), then the tests not
measured yet, every fast, medium and slow test and every test tagged `staging` (any speed) run within
`budget_release` (setting in `mattflow`, 1800 s); over it the agent makes them faster, 3 rounds, then blocked; red:
5 rounds; no test run never passes. Green:
dev is merged into the staging branch (in the folder holding it, which must be clean, else in the slot) and core makes
the version (`version make`, `echo:new-version`); staging is merged back into dev. Blocked, or to finish again:
`python _echo/echo.py run mattflow finish-release ID`. `python _echo/echo.py run release` stays a manual release
that bypasses this gate. Bundle `tasks` 10: a type's
`default_tier` in tasks.d gives new tasks of that type a tier when none is named. Bundle `tests` 12: the tag `staging`
(the test must pass at release).

    python _echo/echo.py bundle upgrade

Tag the tests that must pass before every release with the framework's category `staging`. The release needs the tier
`senior` in `tiers` of `_echo/config.json`. Bundle `matt-flow` 18 needs bundle `tasks` 10 (`default_tier`): upgrade both. Restart a running runner.
