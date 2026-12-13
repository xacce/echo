bump: minor
For a machine that has used agents.calls format 1, finish or recover outstanding calls with the old set
and let reservations expire. Stop all runners and clients sharing ECHO_HOME. Upgrade each project to
the new agents bundle and run `python _echo/client/echo.py agents upgrade --stopped` once before restarting.
The operation preserves session files, quotas and the journal. New machines need no migration.
