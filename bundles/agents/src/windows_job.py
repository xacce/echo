"""Private Windows supervisor. Join the job before the CLI can create descendants."""
import ctypes
import subprocess
import sys
import time
from ctypes import wintypes


TIMEOUT_CODE = 124


class BasicLimits(ctypes.Structure):
    _fields_ = [("times", ctypes.c_int64 * 2), ("flags", wintypes.DWORD),
                ("working_set", ctypes.c_size_t * 2), ("count", wintypes.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]


class Limits(ctypes.Structure):
    _fields_ = [("basic", BasicLimits), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]


class Accounting(ctypes.Structure):
    _fields_ = [("times", ctypes.c_int64 * 4), ("faults", wintypes.DWORD), ("total", wintypes.DWORD),
                ("active", wintypes.DWORD), ("terminated", wintypes.DWORD)]


def birth(pid):
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    handle = k.OpenProcess(0x1000 | 0x100000, False, pid)  # QUERY_LIMITED_INFORMATION | SYNCHRONIZE
    if not handle:
        return None if ctypes.get_last_error() == 87 else "unknown"
    h = wintypes.HANDLE(handle)
    try:
        if k.WaitForSingleObject(h, 0) == 0:
            return None
        times = [ctypes.c_uint64() for _ in range(4)]
        if k.GetProcessTimes(h, *(ctypes.byref(t) for t in times)):
            return str(times[0].value)
        return "unknown"
    finally:
        k.CloseHandle(h)


def expired(owner, deadline):
    if not owner:
        return False
    pid, started = owner
    current = birth(pid)
    return (time.monotonic() >= deadline or current is None
            or (current != "unknown" and started not in (current, "unknown")))


def run(argv, owner=None, deadline=None):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    job = wintypes.HANDLE(kernel.CreateJobObjectW(None, None))
    limits = Limits(BasicLimits(flags=0x2000))  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not job or not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.AssignProcessToJobObject(job, wintypes.HANDLE(-1)):
        raise ctypes.WinError(ctypes.get_last_error())
    # The supervisor holds the only job handle until process exit, including on timeout.
    if expired(owner, deadline):
        return TIMEOUT_CODE
    with subprocess.Popen(argv, stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr) as child:
        while True:
            try:
                timeout = min(.2, max(0, deadline - time.monotonic())) if owner else None
                code = child.wait(timeout=timeout)
                break
            except subprocess.TimeoutExpired:
                if expired(owner, deadline):
                    child.kill()
                    return TIMEOUT_CODE
    info = Accounting()
    while kernel.QueryInformationJobObject(job, 1, ctypes.byref(info), ctypes.sizeof(info), None):
        if info.active == 1:
            return code
        if expired(owner, deadline):
            return TIMEOUT_CODE
        time.sleep(.05)
    raise ctypes.WinError(ctypes.get_last_error())


if __name__ == "__main__":
    if sys.argv[1] == "--watch":
        sys.exit(run(sys.argv[5:], (int(sys.argv[2]), sys.argv[3]), float(sys.argv[4])))
    sys.exit(run(sys.argv[1:]))
