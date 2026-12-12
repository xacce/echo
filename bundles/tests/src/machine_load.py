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
wall second spends 1 / multiplier(others' CPU over it) of the budget, so a run is killed only when the clean seconds
are spent, never for the time the machine's load took. CPU only: disk busy time has no per-process split (and on
Windows read_time + write_time overlaps), so a run's own copies and git would read as others' disk load and stretch
its own budget on an idle machine. Others: everything but the run's process tree (its adapters, in every slot it
borrowed, and what they start), whose CPU is the run's own work, ended processes included:
  Windows  the run's process joins a Job object on the first sample; every process it starts from then on is in
           the job, detached ones too, and the job's accounting (TotalUserTime + TotalKernelTime) keeps the CPU of
           those that ended. The job allows breakaway: a process started with CREATE_BREAKAWAY_FROM_JOB (studio's
           detach) leaves it and is others. Without the job (it cannot be made): the live tree per process, and a
           process that ends between two samples loses its last interval to the others; the verdict says so and
           why ("own CPU: live processes only (no job: ERROR)")
  POSIX    the live tree's CPU plus its children_user / children_system: a reaped child's time moves into its
           parent's, so the sum's growth is the tree's work. A process whose parent ended before it (a double fork,
           a detached one outliving its test) is reaped by init and its time is lost to the others
A sample that fails is no load (the clock never stops); the verdict says how many failed and the first error.
Without psutil every sample is no load: clean seconds are wall seconds.
"""
import os
import threading
import time

try:
    import psutil
except ImportError:  # optional: `pip install psutil` for the interpreter of the set; limits are then unscaled
    psutil = None

CAP = 5.0  # the most a limit grows under load
TICK = 1.0  # seconds between a budget's load samples
_process = None
_job = None  # Windows: the run's Job object once made; False when it cannot be
_job_error = None  # why it cannot be: the first error
_CHILDREN = os.name != "nt"  # a reaped child's CPU time is in its parent's children_user / children_system
# what reading a counter can raise: psutil's own (NoSuchProcess: a process ended meanwhile) are not OSErrors
ERRORS = (OSError, *((psutil.Error,) if psutil is not None else ()))


def _own_seconds() -> float | None:
    """CPU seconds of this process and its waited children."""
    global _process
    try:
        _process = _process or psutil.Process()
        t = _process.cpu_times()
    except ERRORS:
        return None
    return t.user + t.system + getattr(t, "children_user", 0.0) + getattr(t, "children_system", 0.0)


def _make_job():
    """A Job object holding this process (so every process it starts from now on), breakaway allowed; its handle."""
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):  # JOBOBJECT_BASIC_LIMIT_INFORMATION
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Limits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION: breakaway is an extended limit
        _fields_ = [("Basic", Basic), ("Io", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = k.GetCurrentProcess.restype = wintypes.HANDLE
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = k.CreateJobObjectW(None, None)
    limits = Limits(Basic(LimitFlags=0x800))  # JOB_OBJECT_LIMIT_BREAKAWAY_OK; no kill on close: it only counts
    if not job or not k.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)) \
            or not k.AssignProcessToJobObject(job, k.GetCurrentProcess()):
        raise ctypes.WinError(ctypes.get_last_error())
    return job


def _job_seconds() -> float | None:
    """Windows: CPU seconds of every process of the run's Job object, ended ones too (made on the first call);
    None elsewhere or without the job."""
    global _job, _job_error
    if os.name != "nt" or _job is False:
        return None
    import ctypes

    class Accounting(ctypes.Structure):  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
        _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
                    ("ThisPeriodTotalUserTime", ctypes.c_int64), ("ThisPeriodTotalKernelTime", ctypes.c_int64),
                    ("TotalPageFaultCount", ctypes.c_uint32), ("TotalProcesses", ctypes.c_uint32),
                    ("ActiveProcesses", ctypes.c_uint32), ("TotalTerminatedProcesses", ctypes.c_uint32)]
    try:
        _job = _job or _make_job()
        info, k = Accounting(), ctypes.WinDLL("kernel32", use_last_error=True)
        k.QueryInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
                                                ctypes.c_void_p]
        if not k.QueryInformationJobObject(_job, 1, ctypes.byref(info), ctypes.sizeof(info), None):
            raise ctypes.WinError(ctypes.get_last_error())
    except OSError as e:
        _job, _job_error = False, f"{type(e).__name__}: {e}"
        return None
    return (info.TotalUserTime + info.TotalKernelTime) / 1e7  # 100 ns units


def _tree_seconds() -> float | dict | None:
    """CPU seconds of this process's tree: its Job object's (Windows), else its live processes' with their reaped
    children's, summed (POSIX), or per process by (pid, start time) where children's time is not kept (Windows
    without the job; a pid used again is another process)."""
    global _process
    job = _job_seconds()
    if job is not None:
        return job
    try:
        _process = _process or psutil.Process()
        procs = [_process, *_process.children(recursive=True)]
    except ERRORS:
        return None
    out = {}
    for p in procs:
        try:
            t = p.cpu_times()
            out[(p.pid, p.create_time())] = (t.user + t.system + getattr(t, "children_user", 0.0)
                                             + getattr(t, "children_system", 0.0))
        except ERRORS:  # ended meanwhile, or not ours to read
            continue
    return sum(out.values()) if _CHILDREN else out


def snapshot(tree: bool = False):
    """(seconds, cpu times, disk counters, own cpu seconds) now, or None without psutil. tree: own is this process's
    tree (a budget's run, `_tree_seconds`), else this process and its waited children (a test)."""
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
    """Own CPU seconds from a to b: seconds (a sum that dropped, a tree's process reaped outside it, is nothing),
    or a tree's per process (one that started meanwhile: all of its own; one that ended meanwhile: nothing)."""
    if a is None or b is None or isinstance(a, dict) != isinstance(b, dict):
        return 0.0
    if isinstance(b, dict):
        return sum(sec - a.get(k, 0.0) for k, sec in b.items())
    return max(0.0, b - a)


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


def multiplier(load: dict | None, cap: float = CAP, of: tuple = ("cpu", "disk")) -> float:
    """1 / (1 - u) for the busiest u of the load's `of` (others' CPU and disk), between 1 and cap; 1 without a
    load."""
    if not load or cap <= 1:
        return 1.0
    u = max(float(load.get(k) or 0) for k in of)
    return round(cap if u >= 1 - 1 / cap else max(1.0, 1 / (1 - u)), 2)


class Meter:
    """The load by others than this process's tree since the previous call (the first: since it was made)."""

    def __init__(self):
        self.last = snapshot(tree=True)

    def __call__(self) -> dict | None:
        now = snapshot(tree=True)
        load, self.last = between(self.last, now), now
        return load

    def note(self) -> str | None:
        """What the verdict must say about the run's own CPU: on Windows without the job, only live processes are
        the run's (one that ends between two samples is others' load)."""
        return None if _job_error is None else f"own CPU: live processes only (no job: {_job_error})"


class Budget:
    """A budget of clean seconds: tick() spends the wall seconds since the last tick at 1 / multiplier(others' CPU
    the meter saw over them; disk is not counted). Also what the verdict says: the wall time, the clean time spent
    and the load seen (time-weighted mean and peak of others' CPU and of the multiplier)."""

    def __init__(self, seconds: float, cap: float = CAP, meter=None, now=time.monotonic):
        self.seconds, self.cap, self.now = float(seconds), cap, now
        self.meter = meter if meter is not None else Meter()
        self.began = self.at = now()
        self.spent = 0.0
        self.seen = {"cpu": [0.0, 0.0], "x": [0.0, 1.0]}  # time-weighted sum, peak
        self.read = False  # a sample had a load (psutil)
        self.failed, self.error = 0, None  # samples whose meter raised, the first one's error
        self.grown = 0.0  # seconds the budget grew by after the run (the filler's window)
        self.lock = threading.Lock()

    def tick(self) -> float:
        """Spends the time since the last tick; the clean seconds left."""
        with self.lock:
            t = self.now()
            try:
                load = self.meter()
            except Exception as e:  # noqa: BLE001  a sample that fails is no load: the clock must never stop
                load, self.failed = None, self.failed + 1
                self.error = self.error or f"{type(e).__name__}: {e}"
            dt, m = max(0.0, t - self.at), multiplier(load, self.cap, of=("cpu",))
            self.spent += dt / m
            self.at = t
            self.read = self.read or load is not None
            for k, v in (("cpu", (load or {}).get("cpu") or 0.0), ("x", m)):
                self.seen[k][0] += v * dt
                self.seen[k][1] = max(self.seen[k][1], v)
            return self.left()

    def absorb(self, other: "Budget") -> None:
        """Adds another budget's spend, wall time and load seen to this one's (the filler window after a run)."""
        with self.lock:
            self.spent += other.spent
            self.at += other.wall()
            self.read = self.read or other.read
            self.failed += other.failed
            self.error = self.error or other.error
            for k, (total, peak) in other.seen.items():
                self.seen[k][0] += total
                self.seen[k][1] = max(self.seen[k][1], peak)

    def grow(self, seconds: float) -> None:
        """The budget grows by `seconds` (a filler window bigger than what was left); the verdict names it."""
        with self.lock:
            self.grown += seconds

    def left(self) -> float:
        return max(0.0, self.seconds + self.grown - self.spent)

    def wall(self) -> float:
        return self.at - self.began

    def verdict(self) -> str:
        """`budget: CLEANs clean of BUDGETs spent in WALLs wall; load by others ...` (one line, read by matt-flow)."""
        wall = self.wall()
        mean = lambda k: self.seen[k][0] / wall if wall > 0 else 0.0  # noqa: E731
        grown = f" + {self.grown:.1f}s for the filler" if self.grown else ""
        head = f"budget: {self.spent:.1f}s clean of {self.seconds:g}s{grown} spent in {wall:.1f}s wall"
        failed = f"; {self.failed} load samples failed, read as no load (first: {self.error})" if self.failed else ""
        note = getattr(self.meter, "note", lambda: None)()
        failed += f"; {note}" if note else ""
        if not self.read:
            why = "its samples failed" if self.failed else "psutil missing"
            return f"{head}; no load read ({why}): clean seconds are wall seconds{failed}"
        return (f"{head}; load by others: cpu {mean('cpu'):.0%} (peak {self.seen['cpu'][1]:.0%}), "
                f"x{mean('x'):.2f} (peak x{self.seen['x'][1]:g}, cap {self.cap:g}){failed}")
