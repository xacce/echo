"""CPU time of the machine and of this collector, from the kernel's own counters — never an external utility.

One object per collector, shared by every reader: it samples once for all of them and reports totals since boot, so
two snapshots of any interval give that interval's load by subtraction; from the second sample on it also reports the
rate over the interval between them. A counter that cannot be read is a null with its reason, and a platform without
machine-wide counters still reports this process's own time.
"""
import ctypes
import os
import time
from pathlib import Path

from .api import measured, missing, pending

WINDOWS = os.name == "nt"
TICKS = 100  # /proc/stat counts in hundredths of a second
NO_COUNTERS = "this platform exposes no machine-wide CPU counters"
NO_BASELINE = "the first sample of a counter is its baseline: the rate comes with the next one"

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
    def read() -> dict:
        """`/proc/stat` (the kernel's ticks) and `os.times()`: the machine's CPU time and this process's."""
        line = next((x for x in Path("/proc/stat").read_text(encoding="ascii").splitlines() if x.startswith("cpu ")),
                    None)
        if line is None:
            raise OSError(0, "no cpu line in /proc/stat")
        ticks = [int(x) for x in line.split()[1:9]]  # user nice system idle iowait irq softirq steal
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

    def __init__(self, read=read, clock=time.monotonic):
        """`read`: where the counters come from (a test gives its own); `clock`: the monotonic seconds of an interval."""
        self.read, self.clock = read, clock
        self.previous = None  # (monotonic, reading) of the last successful sample

    def sample(self) -> dict:
        """{"values", "resources", "problems"}: a counter that cannot be read never loses the others."""
        values = {}
        resources = {"cpu": {"logical": os.cpu_count() or 1}}
        now = self.clock()
        try:
            current = self.read()
        except (OSError, ValueError) as exc:
            why = f"the CPU counters could not be read ({type(exc).__name__})"
            for name, unit in (("cpu.used", "fraction"), ("cpu.seconds", "s"),
                               ("monitor.used", "fraction"), ("monitor.seconds", "s")):
                values[name] = missing(unit, reason=why)
            return {"values": values, "resources": resources, "problems": [why]}
        problems = []
        source, own_source = current["source"], current["own_source"]
        if current["busy"] is None:
            values["cpu.seconds"] = missing("s", source=source, reason=NO_COUNTERS)
            values["cpu.used"] = missing("fraction", source=source, reason=NO_COUNTERS)
            problems.append(NO_COUNTERS)
        else:
            values["cpu.seconds"] = measured(current["busy"], "s", source=source)
            values["cpu.used"] = (self.rate("busy", current, now, source=source, whole="total") if self.previous
                                  else pending("fraction", source=source, reason=NO_BASELINE))
        if current["own"] is None:
            why = f"{own_source} does not report this process's CPU time"
            values["monitor.seconds"] = missing("s", source=own_source, reason=why)
            values["monitor.used"] = missing("fraction", source=own_source, reason=why)
            problems.append(why)
        else:
            values["monitor.seconds"] = measured(current["own"], "s", source=own_source)
            values["monitor.used"] = (self.rate("own", current, now, source=own_source,
                                                logical=resources["cpu"]["logical"]) if self.previous
                                      else pending("fraction", source=own_source, reason=NO_BASELINE))
        self.previous = (now, current)
        return {"values": values, "resources": resources, "problems": problems}

    def rate(self, field: str, current: dict, now: float, *, source: str, whole=None, logical: int = 1) -> dict:
        """The growth of `field` since the previous sample as a share: of `whole`'s growth, or of what the machine
        could have done in the interval (`logical` processors busy the whole time) when `whole` is None.

        A share stays within 0..1: counter granularity moves a sum by a tick, not the load by more than itself.
        """
        previous_at, previous = self.previous
        interval = now - previous_at
        grown = current[whole] - previous[whole] if whole else interval * logical
        moved = current[field] - previous[field]
        if interval <= 0 or grown <= 0 or moved < 0:
            reason = ("the counter went backwards since the previous sample" if moved < 0
                      else "the counters did not move since the previous sample")
            return pending("fraction", source=source, reason=reason)
        return measured(min(1.0, max(0.0, moved / grown)), "fraction", interval=interval, source=source)
