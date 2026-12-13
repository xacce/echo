bump: minor
Machine-selected calls share admission, reservations and sessions across projects. A runner service refreshes
local quotas every poll_seconds (300), or active_poll_seconds (60) while in use. Reservations last
reserve_seconds (600). All three settings belong in agents in ECHO_HOME/settings.json. With no service,
calls use the same files and refresh stale quotas on demand.
The calls store now uses format 2. On machines with format 1, drain calls and reservations, stop every
runner and agent client sharing ECHO_HOME, then run agents upgrade --stopped once. Update all sets before
restarting. Old clients cannot write the new format. The client now keeps default logs in its clone.
