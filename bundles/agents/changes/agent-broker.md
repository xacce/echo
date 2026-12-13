bump: minor
Machine-selected calls share admission, reservations and sessions across projects. A runner service refreshes
local quotas every poll_seconds (300), or active_poll_seconds (60) while in use. Reservations last
reserve_seconds (600). All three settings belong in agents in ECHO_HOME/settings.json. With no service,
calls use the same files and refresh stale quotas on demand.
