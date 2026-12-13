"""Starting, identifying and stopping local child processes without a daemon."""
import os
import signal
import subprocess
import threading
from pathlib import Path


def spawn(argv, cwd, out, env, stdin, started=None):
    proc = subprocess.Popen(argv, cwd=cwd, stdout=out, stderr=subprocess.STDOUT,
                            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL, env=env,
                            encoding="utf-8", errors="replace", start_new_session=os.name != "nt")
    if started:
        try:
            started(proc)
        except BaseException:
            stop(proc)
            raise
    if stdin is not None:
        # A child which reads late or never must not delay its caller's timeout.
        threading.Thread(target=_feed, args=(proc, stdin), daemon=True).start()
    return proc


def _feed(proc, text):
    try:
        with proc.stdin:
            proc.stdin.write(text)
    except (OSError, ValueError):
        pass


def _windows_birth(pid):
    import ctypes
    from ctypes import wintypes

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


def birth(pid):
    """None only for a confirmed exit. Never release a place on an access error."""
    if os.name == "nt":
        return _windows_birth(pid)
    try:
        if Path("/proc/self/stat").is_file():
            fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1].split()
            return None if fields[0] in (b"Z", b"X") else fields[19].decode()
        result = subprocess.run(["ps", "-p", str(pid), "-o", "stat=,lstart="], capture_output=True, text=True)
        if result.returncode == 1 and not result.stdout.strip():
            return None
        state, started = result.stdout.split(maxsplit=1)
        return None if state.startswith("Z") else started.strip()
    except (FileNotFoundError, ProcessLookupError):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
        except PermissionError:
            pass
    except (OSError, ValueError, IndexError):
        pass
    return "unknown"


def running(record):
    if not record.get("pid"):
        return False
    current = birth(record["pid"])
    return current is not None and (current == "unknown" or record["birth"] in (current, "unknown"))


def _stop_descendants(pid):
    # A custom adapter may share our process group. Freeze the parent before finding its
    # children, recursively, so it cannot keep spawning while the tree is being stopped.
    try:
        os.kill(pid, signal.SIGSTOP)
    except ProcessLookupError:
        return
    try:
        rows = subprocess.check_output(["ps", "-A", "-o", "pid=,ppid="], text=True)
        for row in rows.splitlines():
            child, parent = map(int, row.split())
            if parent == pid:
                _stop_descendants(child)
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def stop(proc):
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            if os.getpgid(proc.pid) == proc.pid:
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                _stop_descendants(proc.pid)
        except ProcessLookupError:
            pass
    proc.wait()
