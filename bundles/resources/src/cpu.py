"""CPU time of the machine and of this collector, from the kernel's own counters — never an external utility.

One object per collector, shared by every reader: it samples once for all of them and reports totals since boot, so
two snapshots of any interval give that interval's load by subtraction; from the second measuring sample of a counter
on it also reports the rate over the interval between them. Every counter keeps its own baseline, so a sample that
could not read one leaves the other's rate intact, a counter that reset is a gap and never a negative load, and a
platform without machine-wide counters still reports this process's own time.
"""
import ctypes
import math
import os
import time
from pathlib import Path

from .api import measured, missing, pending

WINDOWS = os.name == "nt"
NO_COUNTERS = "this platform exposes no machine-wide CPU counters"
NO_BASELINE = "the first sample of a counter is its baseline: the rate comes with the next one"


def _usable(*numbers) -> bool:
    """Every one is a number and finite: a reading a share can be computed from."""
    return all(isinstance(number, (int, float)) and not isinstance(number, bool) and math.isfinite(number)
               for number in numbers)


def _ticks() -> int:
    """/proc/stat's ticks a second (USER_HZ): this machine's, or the usual 100 when it does not say."""
    try:
        return int(os.sysconf("SC_CLK_TCK"))
    except (AttributeError, ValueError, OSError):
        return 100


if WINDOWS:
    from ctypes import wintypes

    KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _FileTime(ctypes.Structure):
        """A 100 ns count: the unit of every CPU time the kernel reports."""
        _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

        def seconds(self) -> float:
            return (self.high << 32 | self.low) / 1e7

    KERNEL32.GetSystemTimes.argtypes = [ctypes.POINTER(_FileTime)] * 3
    KERNEL32.GetProcessTimes.argtypes = [wintypes.HANDLE, ctypes.POINTER(_FileTime), ctypes.POINTER(_FileTime),
                                         ctypes.POINTER(_FileTime), ctypes.POINTER(_FileTime)]
    KERNEL32.GetCurrentProcess.restype = wintypes.HANDLE

    def read() -> dict:
        """GetSystemTimes: the machine's idle and busy time; GetProcessTimes: the same of this process.

        Kernel time includes the idle time, so busy is kernel + user - idle.
        """
        idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
        if not KERNEL32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            raise OSError(ctypes.get_last_error(), "GetSystemTimes failed")
        kernel_seconds, user_seconds = kernel.seconds(), user.seconds()
        reading = {"source": "GetSystemTimes", "idle": idle.seconds(),
                   "busy": kernel_seconds + user_seconds - idle.seconds(), "total": kernel_seconds + user_seconds,
                   "own": None, "own_source": "GetProcessTimes"}
        own = _FileTime(), _FileTime(), _FileTime(), _FileTime()  # created, exited, kernel, user
        if KERNEL32.GetProcessTimes(KERNEL32.GetCurrentProcess(), *map(ctypes.byref, own)):
            reading["own"] = own[2].seconds() + own[3].seconds()
        return reading

elif Path("/proc/stat").is_file():
    TICKS = _ticks()

    def read() -> dict:
        """`/proc/stat` (the kernel's ticks) and `os.times()`: the machine's CPU time and this process's."""
        line = next((x for x in Path("/proc/stat").read_text(encoding="ascii").splitlines() if x.startswith("cpu ")),
                    None)
        if line is None:
            raise ValueError("no cpu line in /proc/stat")
        fields = line.split()[1:9]  # user nice system idle iowait irq softirq steal
        if len(fields) < 5:
            raise ValueError("the cpu line of /proc/stat is too short")
        ticks = [int(x) for x in fields]
        idle = ticks[3] + ticks[4]
        own = os.times()
        return {"source": "/proc/stat", "idle": idle / TICKS, "total": sum(ticks) / TICKS,
                "busy": (sum(ticks) - idle) / TICKS, "own": own.user + own.system, "own_source": "os.times"}

else:
    def read() -> dict:
        """Only this process's own time: this platform has no machine-wide CPU counters to read."""
        own = os.times()
        return {"source": "", "idle": None, "total": None, "busy": None,
                "own": own.user + own.system, "own_source": "os.times"}


class CPU:
    """One sample of the machine's CPU and of this collector's own: totals since boot, and the interval's rates."""

    name = "cpu"
    metrics = {"cpu.seconds": "s", "cpu.used": "fraction", "monitor.seconds": "s", "monitor.used": "fraction"}
    resources = {"cpu.logical": "count"}

    def __init__(self, read=read, clock=time.monotonic):
        """`read`: where the counters come from (a test gives its own); `clock`: the monotonic seconds of an interval."""
        self.read, self.clock = read, clock
        self.baseline = {}  # field -> (monotonic, its value, the whole it is a share of or None)

    def sample(self) -> dict:
        """{"values", "resources", "problems"}: a counter that cannot be read never loses the others."""
        values = {}
        now = self.clock()
        logical = os.cpu_count()
        resources = {"cpu.logical": measured(logical, "count", source="os.cpu_count") if logical else
                     missing("count", source="os.cpu_count", reason="the OS does not say how many processors it has")}
        try:
            current = self.read()
        except (OSError, ValueError, IndexError) as exc:
            why = f"the CPU counters could not be read ({type(exc).__name__})"
            for name, unit in self.metrics.items():
                values[name] = missing(unit, reason=why)
            return {"values": values, "resources": resources, "problems": [why]}
        problems = []
        source, own_source = current["source"], current["own_source"]
        if current["busy"] is None or current["total"] is None:
            values["cpu.seconds"] = missing("s", source=source, reason=NO_COUNTERS)
            values["cpu.used"] = missing("fraction", source=source, reason=NO_COUNTERS)
            problems.append(NO_COUNTERS)
        elif not _usable(current["busy"], current["total"]):
            why = "the machine's CPU counters gave a number that is not finite"
            values["cpu.seconds"] = missing("s", source=source, reason=why)
            values["cpu.used"] = missing("fraction", source=source, reason=why)
            problems.append(why)
        else:
            values["cpu.seconds"] = measured(current["busy"], "s", source=source)
            values["cpu.used"] = self.share("busy", current["busy"], current["total"], now, source=source)
        if current["own"] is None:
            why = f"{own_source} does not report this process's CPU time"
            values["monitor.seconds"] = missing("s", source=own_source, reason=why)
            values["monitor.used"] = missing("fraction", source=own_source, reason=why)
            problems.append(why)
        elif not _usable(current["own"]):
            why = "this process's CPU time is not finite"
            values["monitor.seconds"] = missing("s", source=own_source, reason=why)
            values["monitor.used"] = missing("fraction", source=own_source, reason=why)
            problems.append(why)
        else:
            values["monitor.seconds"] = measured(current["own"], "s", source=own_source)
            if logical:
                values["monitor.used"] = self.share("own", current["own"], None, now, source=own_source,
                                                    logical=logical)
            else:  # a share of a capacity nobody told us is no share at all
                values["monitor.used"] = missing("fraction", source=own_source,
                                                 reason="the OS does not say how many processors it has")
        return {"values": values, "resources": resources, "problems": problems}

    def share(self, field: str, value: float, whole, now: float, *, source: str, logical: int = 1) -> dict:
        """The growth of `field` since its last measured sample as a share: of `whole`'s growth, or of what the
        machine could have done in the interval (`logical` processors busy the whole time) when `whole` is None.

        A field's baseline advances only when a real interval was measured: not when time did not pass (a clock that
        went back keeps the baseline), not when the counters did not move at all, and it starts over when a counter
        reset. Zero growth of the field over a growing whole is a measured 0.0 (a machine that was idle); a share that
        cannot be computed — no baseline, no time passed, the counters did not move, a counter that went backwards —
        is `pending`, never a zero."""
        if not _usable(value, now) or (whole is not None and not _usable(whole)):
            return missing("fraction", source=source, reason="not a finite number")
        prior = self.baseline.get(field)
        if prior is None:
            self.baseline[field] = (now, value, whole)
            return pending("fraction", source=source, reason=NO_BASELINE)
        previous_at, previous, previous_whole = prior
        interval = now - previous_at
        if interval <= 0:
            return pending("fraction", source=source, reason="no time passed since the previous sample")
        grown = whole - previous_whole if whole is not None else interval * logical
        if grown < 0:  # the whole counter went backwards: a reset, not a negative interval
            self.baseline[field] = (now, value, whole)
            return pending("fraction", source=source, reason="the counters went backwards since the previous sample")
        if grown == 0:
            return pending("fraction", source=source, reason="the counters did not move since the previous sample")
        moved = value - previous
        self.baseline[field] = (now, value, whole)
        if moved < 0:
            return pending("fraction", source=source, reason="the counter went backwards since the previous sample")
        return measured(min(1.0, max(0.0, moved / grown)), "fraction", interval=interval, source=source)
