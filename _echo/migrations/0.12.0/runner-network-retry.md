bump: minor

The runner retries a run that broke on a network error (ECONNRESET, a timeout, the provider's 5xx) with the same agent, up to 3 times in a row (`network_retries` in the runner config), before a fallback or blocked.

    python _echo/echo.py bundle upgrade

Restart a running runner (`run runner stop`, then `run runner start --detach`). Tasks a network error already blocked stay blocked: `python _echo/echo.py run tasks move ID repeat --reason "network error"`.
