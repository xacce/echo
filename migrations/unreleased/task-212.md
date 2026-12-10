bump: patch

matt-flow and tests: their knowledge now tells an agent only what it does. The tests pipeline is gone from
`knowledge/matt-flow.md` (the `tests` task and its 5-minute budget, `mattflow pick`, the hand-in's 10 minutes,
too-slow reruns, the filler, the merge-dev reruns, the refresh drafts, the release test gate) and from
`knowledge/tests.md` (a run's budget, actuality, `tests merged`, the filler). How the system runs is in
`docs/design/` (`release-flow.md`, `tests.md`); the bundles' own descriptions, `README.md` and `run mattflow
--help` still spell the same pipeline out, as a person's view and the script's help, not what an agent reads.
What stays: agents do not run tests (build + `run tests lint`), and how to write, tag and group a test.

Bundles matt-flow 22, tests 16:

    python _echo/echo.py bundle upgrade

Nothing to change by hand.
