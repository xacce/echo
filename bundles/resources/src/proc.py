"""Process identity: a pid alone is reused by the OS, (pid, birth) is not.

The collector's parent is the runner that started it: the collector ends with it, also when the runner died without
stopping its services. Nothing here is shared with another unit — a unit reaches another's code only through its
exports, and the collector belongs to no other unit.
"""
import os
from pathlib import Path

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    QUERY = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
    SYNCHRONIZE = 0x00100000
    WAIT_TIMEOUT = 258
    DENIED = 5

    class _FileTime(ctypes.Structure):
        _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

    KERNEL32.OpenProcess.restype = wintypes.HANDLE
    KERNEL32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    KERNEL32.CloseHandle.argtypes = [wintypes.HANDLE]
    KERNEL32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    KERNEL32.GetProcessTimes.argtypes = [wintypes.HANDLE, ctypes.POINTER(_FileTime), ctypes.POINTER(_FileTime),
                                         ctypes.POINTER(_FileTime), ctypes.POINTER(_FileTime)]

    def birth(pid: int):
        """The token of this run of `pid`: its start time; None when it is gone, "unknown" when that cannot be told."""
        handle = KERNEL32.OpenProcess(QUERY | SYNCHRONIZE, False, pid)
        if not handle:
            return "unknown" if ctypes.get_last_error() == DENIED else None
        try:
            state = KERNEL32.WaitForSingleObject(handle, 0)
            if state == 0:  # WAIT_OBJECT_0: it has exited
                return None
            if state != WAIT_TIMEOUT:
                return "unknown"
            created, exited, kernel, user = _FileTime(), _FileTime(), _FileTime(), _FileTime()
            if not KERNEL32.GetProcessTimes(handle, *map(ctypes.byref, (created, exited, kernel, user))):
                return "unknown"
            return str(created.high << 32 | created.low)
        finally:
            KERNEL32.CloseHandle(handle)
else:
    def birth(pid: int):
        """The token of this run of `pid`: its start time where /proc gives it (Linux); elsewhere "unknown" while the
        process lives — no start token is readable without a utility there — and None when it is gone."""
        if pid <= 0:
            return None
        if Path("/proc").is_dir():
            try:
                stat = Path(f"/proc/{pid}/stat").read_bytes()
            except FileNotFoundError:
                return None
            except OSError:
                return "unknown"
            fields = stat.rsplit(b") ", 1)[-1].split()
            if not fields or fields[0] in (b"Z", b"X"):
                return None
            return fields[19].decode() if len(fields) > 19 else "unknown"
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
        except OSError:
            return "unknown"
        return "unknown"


def running(record: dict) -> bool:
    """Whether the process `record` (`{"pid", "birth"}`) is still the one it was: a reused pid is not."""
    pid = record.get("pid")
    if not pid:
        return False
    current = birth(pid)
    if current is None:
        return False
    return current == "unknown" or record.get("birth") in (current, "unknown")
