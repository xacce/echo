bump: minor
Machine-selected calls share admission, reservations and sessions across projects. A runner service refreshes
local quotas every poll_seconds (300), or active_poll_seconds (60) while in use. Reservations last
reserve_seconds (600). All three settings belong in agents in ECHO_HOME/settings.json. With no service,
calls use the same files and refresh stale quotas on demand.
The calls store now uses format 2. For a machine that has used format 1, finish or recover outstanding calls
with the old set and let reservations expire. Stop all runners and agent clients sharing ECHO_HOME, upgrade
each project to the new agents bundle and update all sets, then run
`python _echo/client/echo.py agents upgrade --stopped` once before restarting. Old clients cannot write the
new format. The operation preserves session files, quotas and the journal; new machines need no migration.
The client now keeps default logs in its clone.
