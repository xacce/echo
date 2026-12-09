bump: minor

matt-flow runs the tests itself: a `tests` task after every work task (the work's tests, then every fast test; red goes back to the same agent session, green opens the PR) and a `tests-slow` task before the chain's end (its failures go to the chain-end agent). Agents no longer run tests, only build and lint. Test speed tags are time limits per test: fast 1.5s, new
`medium` 5s, slow 15s, very-slow 150s (`tests.limits`); a test over its limit fails as too-slow. `tests run
--budget S` kills a run over S seconds; `--id` selects tests; long runs borrow free slots (`slots reserve --detach`)
and run in parallel (`tests.parallel`). In matt-flow the work's own tests (any speed) and the project's tests but
slow/very-slow each get 5 minutes; when the project's do not fit, the agent picks the tests that matter
(`run mattflow pick`), which then run within 3 minutes. New bundle `problems` (red flags any script records; Studio shows them in red on top). The runner sets the claude prompt-cache TTL per task (field `ttl`, `prepare`'s `ttl`, else `runner.ttl`, default 1h; human checks 5m) and records a problem when a session resumes past its TTL.

    python _echo/echo.py bundle upgrade

Restart a running runner (`run runner stop`, then `run runner start --detach`). Chains planned before go on in their old shape (their work tasks run the tests and open the PR themselves).
