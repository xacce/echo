bump: minor
A new unit: the machine's collector (`resources serve`), one per machine for every project, runner and slot. The first
to take the machine store's lock serves, the others stand by and take over when it ends; the collector ends with the
runner that started it. It publishes a snapshot of the machine — the CPU's time since boot and its rate over the
sample interval, the collector's own cost, the processors the machine has — as values with their unit, interval,
source and quality; a source that cannot be read is a null with its reason, never a zero, and a counter that reset is
a gap, not a negative load. `resources snapshot` prints it, `--json` the whole document; the exported `api` module
reads it, and reads never wait for a poll or a write. A rendezvous that is not the collector's — another echo's
protocol, a reused port, a broken file — is refused with its reason.
