bump: minor

Bundle `matt-flow` 18: the release. A person makes it, `python _echo/echo.py run tasks add "Release" --type release`
(tier senior unless named), and releases it with `run tasks release ID`; one at a time, a blocked one holds the next.
Its agent works in a slot on `release/<id>` made from dev; then the unmeasured, fast, medium and slow tests and
every test tagged `staging` run within `budget_release` (`mattflow` setting, 1800 s); over it the agent makes them
faster, 3 rounds, red 5, then blocked. Green: the branch becomes dev, dev is merged into staging, core makes the
version (`version make`); staging goes back into dev. A merge-dev waits while a release's tests run. Rerun:
`python _echo/echo.py run mattflow finish-release ID`. `run release` stays a manual release that bypasses this gate.
Bundle `tasks` 10: a type's `default_tier` in tasks.d. Bundle `tests` 12: the tag `staging`.

    python _echo/echo.py bundle upgrade

Upgrade `tasks` with `matt-flow` (18 needs 10). Tag the tests that must pass before every release `staging`. The
release needs the tier `senior` in `tiers` of `_echo/config.json`. A fresh clone: run `python _echo/echo.py run
tests run --unmeasured` once before the first release. Restart a running runner.
