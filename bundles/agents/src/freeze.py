"""Hold a local process tree still while the adapter checks its tool boundary."""
import os
import signal
import subprocess
import time
from contextlib import contextmanager, ExitStack


def windows_children(pid):
    import ctypes as c
    from ctypes import wintypes as w

    class Entry(c.Structure):
        _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD), ("heap", c.c_size_t),
                    ("module", w.DWORD), ("threads", w.DWORD), ("parent", w.DWORD),
                    ("priority", w.LONG), ("flags", w.DWORD), ("exe", w.WCHAR * 260)]

    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.restype = w.HANDLE
    snapshot = w.HANDLE(kernel.CreateToolhelp32Snapshot(2, 0))  # TH32CS_SNAPPROCESS
    try:
        entry = Entry(size=c.sizeof(Entry))
        if not kernel.Process32FirstW(snapshot, c.byref(entry)):
            raise c.WinError(c.get_last_error())
        children = []
        while True:
            if entry.parent == pid:
                children.append(entry.pid)
            if not kernel.Process32NextW(snapshot, c.byref(entry)):
                if c.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                    raise c.WinError(c.get_last_error())
                return children
    finally:
        kernel.CloseHandle(snapshot)


def suspend_windows(pid, stack):
    import ctypes as c
    from ctypes import wintypes as w
    kernel = c.WinDLL("kernel32", use_last_error=True)
    nt = c.WinDLL("ntdll")
    kernel.OpenProcess.restype = w.HANDLE
    handle = w.HANDLE(kernel.OpenProcess(0x0800, False, pid))  # PROCESS_SUSPEND_RESUME
    if not handle:
        raise c.WinError(c.get_last_error())
    stack.callback(kernel.CloseHandle, handle)
    resume = nt.NtResumeProcess
    if nt.NtSuspendProcess(handle) != 0:
        raise OSError("cannot suspend agent")
    stack.callback(resume, handle)
    return windows_children(pid)


def resume_posix(pid):
    try:
        os.kill(pid, signal.SIGCONT)
    except ProcessLookupError:
        pass


def suspend_posix(pid, stack):
    os.kill(pid, signal.SIGSTOP)
    stack.callback(resume_posix, pid)
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        rows = subprocess.check_output(["ps", "-A", "-o", "pid=,ppid=,stat="], text=True, timeout=1)
        processes = [line.split() for line in rows.splitlines()]
        if any(int(child) == pid and state.startswith("T") for child, _, state in processes):
            return [int(child) for child, parent, state in processes if int(parent) == pid and not state.startswith("Z")]
        time.sleep(.01)
    raise TimeoutError("agent did not stop")


@contextmanager
def tree(proc):
    """Stop parents before enumerating children. Undo partial suspension on any uncertainty."""
    suspend = suspend_windows if os.name == "nt" else suspend_posix
    with ExitStack() as stack:
        try:
            pending = [proc.pid] if proc.poll() is None else []
            seen = set()
            while pending:
                pid = pending.pop()
                if pid in seen or pid == os.getpid():
                    raise OSError("ambiguous agent tree")
                seen.add(pid)
                pending.extend(suspend(pid, stack))
            held = bool(seen) and proc.poll() is None
        except (OSError, AttributeError, ValueError, subprocess.SubprocessError):
            stack.close()
            held = False
        yield frozenset(seen) if held else frozenset()
