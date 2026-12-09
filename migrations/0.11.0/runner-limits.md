bump: minor

The runner no longer blocks a task when its agent hits the account usage limit: it waits for the reset and goes on.

    python _echo/echo.py bundle upgrade

Restart a running runner (`run runner stop`, then `run runner start --detach`). Tasks a limit already blocked with "no agent could run the task" stay blocked: `python _echo/echo.py run tasks move ID repeat --reason "usage limit reset"`.
