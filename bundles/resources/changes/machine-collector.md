bump: minor
A new unit: the machine's collector (`resources serve`), one per machine for every project, runner and slot. The first
to take the machine store's lock serves, the others stand by and take over when it ends; the collector ends cleanly
with the runner that started it — the runner's normal stop closes the service's stdin (`stop: stdin` on
`runner:services`, `ECHO_STOP_ON_STDIN`), POSIX sends SIGTERM, a dead runner is noticed by its process — draining and
closing its history, removing its endpoint and releasing the lock; a reader told an endpoint whose process is gone
knows it is not running. Its settings are the unit schema's defaults and `ECHO_HOME/settings.json` (unknown keys and
bad values refused), never a project's local configure, which it ignores and names once. It publishes a snapshot of
the machine — the CPU's time since boot and its rate over the sample interval, the collector's own cost, the
processors the machine has — as records with their unit, interval, source and quality; a source that cannot be read
is a null with its reason, never a zero, a counter that reset is a gap, not a negative load, an idle machine is a
measured zero, and a source that breaks leaves its last records (values and resources) marked `stale` while the
others go on. Each collector run is an epoch that opens and closes its history in
`ECHO_HOME/state/resources/history/` (scratch, a bounded buffer written in batches and turned to one previous file):
what overflowed or failed to write is counted as lost in every sample. `resources snapshot` prints the snapshot,
`--json` the whole document; the exported `api` module reads it from any unit that requires resources, and reads
never wait for a poll or a write. Another echo's protocol or snapshot version, a reused port, a broken endpoint —
each is refused with its reason.
