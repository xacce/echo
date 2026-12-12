bump: minor

matt-flow 46: a test run over its budget no longer blocks the task after 3 rounds, and neither does a test run that comes back only too-slow (also run alone): chain-end and post-merge-tests (budget_end) and release (budget_release) send the work back to its agent every time, the way they did below the limit. The counters those limits kept go with them (fields `over_rounds`, `slow_rounds`), and the notes an agent reads no longer count the rounds of a test run, tell it what the system will do with a load note, or promise a rerun; the release's note no longer says the tests it had not measured are measured now. Unchanged: red test runs (chain-end 99 rounds; release 5, then blocked), the owner check's and the dev branch's rounds.

Update the bundle:

    python _echo/echo.py bundle upgrade

A task already blocked for one of these limits is not moved: move it on by hand.
