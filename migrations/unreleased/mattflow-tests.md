bump: minor

matt-flow runs the tests itself: a `tests` task after every work task (the work's tests, then every fast test; red goes back to the same agent session, green opens the PR) and a `tests-slow` task before the chain's end (its failures go to the chain-end agent). Agents no longer run tests, only build and lint; very-slow tests never run in matt-flow. New bundle `problems` (red flags any script records; Studio shows them in red on top). The runner sets the claude prompt-cache TTL per task (field `ttl`, `prepare`'s `ttl`, else `runner.ttl`, default 1h; human checks 5m) and records a problem when a session resumes past its TTL.

    python _echo/echo.py bundle upgrade

Restart a running runner (`run runner stop`, then `run runner start --detach`). Chains planned before go on in their old shape (their work tasks run the tests and open the PR themselves).
