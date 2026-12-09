"""How loaded the machine is while a test runs, by others than the test, and how much its speed limit grows for it.

No polling: `snapshot()` reads psutil's counters (CPU times, disk busy time, this process's CPU time) when a test
starts and ends, in the test's own process; `between(a, b)` turns two snapshots into the busy share of the
interval, 0..1, per resource:
  cpu   share of all cores busy with other work than this process and its waited children (the test's own work
        is not load that excuses it: a CPU-bound test on 2 cores alone is 0, not 0.5). Windows, Linux, macOS:
        cpu_times; Linux iowait counts as idle
  own   share of all cores this process and its waited children used
  disk  share of the wall time the disks were busy: busy_time where psutil has it (Linux), else read_time +
        write_time (Windows, macOS), which is the time IOs were in flight: several at once make it exceed the
        wall time (capped at 1), so it reads high. The test's own IO is not subtracted (psutil has no per-process
        disk time): a test doing heavy IO excuses itself a little
`multiplier(load, cap)`: the limit grows by 1 / (1 - u) for the busier resource, 1 on an idle machine, up to
`cap`. CPU slows a test only when the cores are short: while the others' and the test's own use stay under
SATURATED of all cores (8 jobs on 16 cores, a single-threaded test beside 7 busy cores of 8) the CPU factor is
1. Past that cpu_times cannot see how many more wait for a core (#42: x4.7), so it is 1 / (1 - cpu): in a parallel
run that keeps every core busy (jobs = cores) the multiplier is the cap by design, and too-slow there catches only
tests over limit x cap. Disk has no own share (psutil has no per-process disk time): 1 / (1 - disk). Without
psutil there is no snapshot, the load is None and the multiplier 1: limits work as without this module.
"""
import time

try:
    import psutil
except ImportError:  # the tests bundle installs it (tests.py deps); limits are then unscaled
    psutil = None

CAP = 5.0  # the most a limit grows under load
SATURATED = 0.9  # share of all cores in use from which the test may wait for one
_process = None


def _own_seconds() -> float | None:
    """CPU seconds of this process and its waited children."""
    global _process
    try:
        _process = _process or psutil.Process()
        t = _process.cpu_times()
    except (OSError, RuntimeError, AttributeError):
        return None
    return t.user + t.system + getattr(t, "children_user", 0.0) + getattr(t, "children_system", 0.0)


def snapshot():
    """(seconds, cpu times, disk counters, own cpu seconds) now, or None without psutil."""
    if psutil is None:
        return None
    try:
        disk = psutil.disk_io_counters()
    except (OSError, RuntimeError, AttributeError):
        disk = None
    try:
        return time.monotonic(), psutil.cpu_times(), disk, _own_seconds()
    except (OSError, RuntimeError):
        return None


def _cpu_split(t) -> tuple[float, float]:
    """(busy, total) seconds; guest time is already in user/nice (as psutil.cpu_percent counts it)."""
    f = t._asdict()
    total = sum(f.values()) - f.get("guest", 0.0) - f.get("guest_nice", 0.0)
    idle = f.get("idle", 0.0) + f.get("iowait", 0.0)
    return total - idle, total


def _disk_ms(d) -> float | None:
    if d is None:
        return None
    if hasattr(d, "busy_time"):
        return float(d.busy_time)
    return float(getattr(d, "read_time", 0) + getattr(d, "write_time", 0))


def between(a, b) -> dict | None:
    """{"cpu": share, "own": share, "disk": share} over the interval from snapshot a to b; None when either is
    missing."""
    if a is None or b is None:
        return None
    wall = b[0] - a[0]
    busy0, total0 = _cpu_split(a[1])
    busy1, total1 = _cpu_split(b[1])
    total, busy = total1 - total0, busy1 - busy0
    own = b[3] - a[3] if a[3] is not None and b[3] is not None else 0.0
    cpu = (busy - own) / total if total > 0 else 0.0
    own = own / total if total > 0 else 0.0
    d0, d1 = _disk_ms(a[2]), _disk_ms(b[2])
    disk = (d1 - d0) / (wall * 1000) if d0 is not None and d1 is not None and wall > 0 else 0.0
    share = lambda x: round(min(1.0, max(0.0, x)), 3)  # noqa: E731
    return {"cpu": share(cpu), "own": share(own), "disk": share(disk)}


def multiplier(load: dict | None, cap: float = CAP) -> float:
    """1 / (1 - u) for the busier resource u, between 1 and cap; CPU only once the cores are short; 1 without a
    load."""
    if not load or cap <= 1:
        return 1.0
    cpu, own, disk = (float(load.get(k) or 0) for k in ("cpu", "own", "disk"))
    u = max(cpu if cpu + own >= SATURATED else 0.0, disk)
    return round(cap if u >= 1 - 1 / cap else max(1.0, 1 / (1 - u)), 2)
