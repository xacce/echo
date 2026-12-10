"""How loaded the machine is while a test runs, by others than the test, and how much its speed limit grows for it.

No polling: `snapshot()` reads psutil's counters (CPU times, disk busy time, this process's CPU time) when a test
starts and ends, in the test's own process; `between(a, b)` turns two snapshots into the busy share of the
interval, 0..1, per resource:
  cpu   share of all cores busy with other work than this process and its waited children (the test's own work
        is not load that excuses it: a CPU-bound test on 2 cores alone is 0, not 0.5). Windows, Linux, macOS:
        cpu_times; Linux iowait counts as idle
  own   share of all cores this process and its waited children used (recorded, not load). Windows reports
        no children's time: a test's subprocesses count as others there
  disk  share of the wall time the disks were busy: busy_time where psutil has it (Linux), else read_time +
        write_time (Windows, macOS), which is the time IOs were in flight: several at once make it exceed the
        wall time (capped at 1), so it reads high. The test's own IO is not subtracted (psutil has no per-process
        disk time): a test doing heavy IO excuses itself a little
`multiplier(load, cap)`: the limit grows by 1 / (1 - u) for the busier of others' CPU and disk, 1 on an idle
machine, up to `cap`. It does not wait for the cores to run short: measured runs here (28 logical cores on 20
physical) slowed 2-4x at 20-60% CPU by others (shared physical cores, caches, clock), the 90th percentile about
1 / (1 - u). In a parallel run that keeps every core busy (jobs = cores) the multiplier is the cap by design
(cpu_times cannot see how many more wait for a core; #42 was x4.7), so too-slow there catches only tests over
limit x cap. Without
psutil there is no snapshot, the load is None and the multiplier 1: limits work as without this module.

`Budget`: a run's budget in clean seconds. Here the load is sampled (every TICK seconds, in the run's process): each
wall second spends 1 / multiplier(the load by others over it) of the budget, so a run is killed only when the clean
seconds are spent, never for the time the machine's load took. Others: everything but the run's process and its
live descendants (its adapters, in every slot it borrowed), whose CPU is the run's own work; a descendant that ends
between two samples loses its last interval to the others (at most TICK of its CPU). Disk is not split, as per test.
Without psutil every sample is no load: clean seconds are wall seconds.
"""
import threading
import time

try:
    import psutil
except ImportError:  # the tests bundle installs it (tests.py deps); limits are then unscaled
    psutil = None

CAP = 5.0  # the most a limit grows under load
TICK = 1.0  # seconds between a budget's load samples
_process = None
# what reading a counter can raise: psutil's own (NoSuchProcess: a process ended meanwhile) are not OSErrors
ERRORS = (OSError, RuntimeError, AttributeError, *((psutil.Error,) if psutil is not None else ()))


def _own_seconds() -> float | None:
    """CPU seconds of this process and its waited children."""
    global _process
    try:
        _process = _process or psutil.Process()
        t = _process.cpu_times()
    except ERRORS:
        return None
    return t.user + t.system + getattr(t, "children_user", 0.0) + getattr(t, "children_system", 0.0)


def _tree_seconds() -> dict | None:
    """CPU seconds of this process and each of its live descendants, by (pid, start time): a pid used again is
    another process."""
    global _process
    try:
        _process = _process or psutil.Process()
        procs = [_process, *_process.children(recursive=True)]
    except ERRORS:
        return None
    out = {}
    for p in procs:
        try:
            t = p.cpu_times()
            out[(p.pid, p.create_time())] = t.user + t.system
        except ERRORS:  # ended meanwhile, or not ours to read
            continue
    return out


def snapshot(tree: bool = False):
    """(seconds, cpu times, disk counters, own cpu seconds) now, or None without psutil. tree: own is this process's
    tree, {(pid, start): cpu seconds} (a budget's run), else this process and its waited children (a test)."""
    if psutil is None:
        return None
    try:
        disk = psutil.disk_io_counters()
    except ERRORS:
        disk = None
    try:
        return time.monotonic(), psutil.cpu_times(), disk, _tree_seconds() if tree else _own_seconds()
    except ERRORS:
        return None


def _own_between(a, b) -> float:
    """Own CPU seconds from a to b: seconds, or a tree's per process (one that started meanwhile: all of its own;
    one that ended meanwhile: nothing)."""
    if a is None or b is None:
        return 0.0
    if isinstance(b, dict):
        return sum(sec - a.get(k, 0.0) for k, sec in b.items()) if isinstance(a, dict) else 0.0
    return b - a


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
    own = _own_between(a[3], b[3])
    cpu = (busy - own) / total if total > 0 else 0.0
    own = own / total if total > 0 else 0.0
    d0, d1 = _disk_ms(a[2]), _disk_ms(b[2])
    disk = (d1 - d0) / (wall * 1000) if d0 is not None and d1 is not None and wall > 0 else 0.0
    share = lambda x: round(min(1.0, max(0.0, x)), 3)  # noqa: E731
    return {"cpu": share(cpu), "own": share(own), "disk": share(disk)}


def multiplier(load: dict | None, cap: float = CAP) -> float:
    """1 / (1 - u) for the busier of others' CPU and disk u, between 1 and cap; 1 without a load."""
    if not load or cap <= 1:
        return 1.0
    u = max(float(load.get("cpu") or 0), float(load.get("disk") or 0))
    return round(cap if u >= 1 - 1 / cap else max(1.0, 1 / (1 - u)), 2)


class Meter:
    """The load by others than this process's tree since the previous call (the first: since it was made)."""

    def __init__(self):
        self.last = snapshot(tree=True)

    def __call__(self) -> dict | None:
        now = snapshot(tree=True)
        load, self.last = between(self.last, now), now
        return load


class Budget:
    """A budget of clean seconds: tick() spends the wall seconds since the last tick at 1 / multiplier(the load the
    meter saw over them). Also what the verdict says: the wall time, the clean time spent and the load seen
    (time-weighted mean and peak per resource, and of the multiplier)."""

    def __init__(self, seconds: float, cap: float = CAP, meter=None, now=time.monotonic):
        self.seconds, self.cap, self.now = float(seconds), cap, now
        self.meter = meter if meter is not None else Meter()
        self.began = self.at = now()
        self.spent = 0.0
        self.seen = {"cpu": [0.0, 0.0], "disk": [0.0, 0.0], "x": [0.0, 1.0]}  # time-weighted sum, peak
        self.read = False  # a sample had a load (psutil)
        self.lock = threading.Lock()

    def tick(self) -> float:
        """Spends the time since the last tick; the clean seconds left."""
        with self.lock:
            t = self.now()
            try:
                load = self.meter()
            except Exception:  # noqa: BLE001  a sample that fails is no load: the clock must never stop
                load = None
            dt, m = max(0.0, t - self.at), multiplier(load, self.cap)
            self.spent += dt / m
            self.at = t
            self.read = self.read or load is not None
            for k, v in (("cpu", (load or {}).get("cpu") or 0.0), ("disk", (load or {}).get("disk") or 0.0),
                         ("x", m)):
                self.seen[k][0] += v * dt
                self.seen[k][1] = max(self.seen[k][1], v)
            return self.left()

    def left(self) -> float:
        return max(0.0, self.seconds - self.spent)

    def wall(self) -> float:
        return self.at - self.began

    def verdict(self) -> str:
        """`budget: CLEANs clean of BUDGETs spent in WALLs wall; load by others ...` (one line, read by matt-flow)."""
        wall = self.wall()
        mean = lambda k: self.seen[k][0] / wall if wall > 0 else 0.0  # noqa: E731
        head = f"budget: {self.spent:.1f}s clean of {self.seconds:g}s spent in {wall:.1f}s wall"
        if not self.read:
            return head + "; no load read (psutil missing): clean seconds are wall seconds"
        return (f"{head}; load by others: cpu {mean('cpu'):.0%} (peak {self.seen['cpu'][1]:.0%}), disk "
                f"{mean('disk'):.0%} (peak {self.seen['disk'][1]:.0%}), x{mean('x'):.2f} (peak "
                f"x{self.seen['x'][1]:g}, cap {self.cap:g})")
