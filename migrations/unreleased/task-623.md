bump: major
Agents now requires broker contract 3 and calls store format 3. For an existing format 1 or 2 store,
finish or recover active calls and let reservations expire with the previous set. Stop all runners
and clients sharing ECHO_HOME. Update every project, then run
`python _echo/client/echo.py agents upgrade --stopped` once before restarting.
Sessions, quotas and journals are preserved. Fresh installations need no upgrade.
