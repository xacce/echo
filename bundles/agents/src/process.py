"""Starting, identifying and stopping local child processes without a daemon."""
import json
import os
import tempfile
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path


TIMEOUT_CODE = 124
JOBS = ("task", "tool")


def job_kind(job: dict) -> str:
    """`task` (a runner task session) or `tool` (a helper call)."""
    kind = job.get("job") or "tool"
    if kind not in JOBS:
        raise ValueError(f"job {kind!r}: expected one of {', '.join(JOBS)}")
    return "tool" if job.get("tools") is False else kind


def worktree(api, cwd, *, strict=True):
    top = api.git("rev-parse", "--show-toplevel", cwd=Path(cwd), check=False)
    if top or not strict:
        return top or None
    # In a repository a failed lookup (including an unsafe or damaged worktree)
    # must not silently redirect the command to the caller's checkout.
    for folder in (Path(cwd), *Path(cwd).parents):
        if (folder / ".git").exists() or ((folder / "HEAD").is_file() and (folder / "objects").is_dir()):
            return api.git("rev-parse", "--show-toplevel", cwd=Path(cwd))
    return None


def spawn(argv, cwd, out, env, stdin, started=None, *, contained=False):
    if started and not contained and os.name == "nt":
        argv = [sys.executable, "-I", str(Path(__file__).with_name("windows_job.py")), *argv]
    proc = subprocess.Popen(argv, cwd=cwd, stdout=out, stderr=subprocess.STDOUT,
                            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL, env=env,
                            encoding="utf-8", errors="replace", start_new_session=not contained and os.name != "nt")
    if not contained and os.name != "nt":
        proc.echo_group = proc.pid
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


def group(proc):
    if os.name == "nt":
        return None
    if hasattr(proc, "echo_group"):
        return proc.echo_group
    try:
        if os.getpgid(proc.pid) == proc.pid:
            return proc.pid
    except ProcessLookupError:
        pass
    return None


def group_alive(pgid):
    if not pgid:
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A group can contain only zombies after the wrapper exits.
    try:
        rows = subprocess.check_output(["ps", "-A", "-o", "pgid=,stat="], text=True)
        return any(int(g) == pgid and not status.startswith("Z") for g, status in
                   (row.split() for row in rows.splitlines()))
    except (OSError, ValueError, subprocess.CalledProcessError):
        return True


def wait(proc, deadline):
    pgid = group(proc)
    code = proc.wait(timeout=max(0, deadline - time.monotonic()) if deadline else None)
    while group_alive(pgid):
        if deadline and time.monotonic() >= deadline:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            return TIMEOUT_CODE
        time.sleep(.05)
    return code


def running(record):
    if not record.get("pid"):
        return False
    current = birth(record["pid"])
    if current is None:
        return group_alive(record.get("pgid"))
    return current == "unknown" or record["birth"] in (current, "unknown")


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


def guarded_json(api, argv, payload, timeout, deadline):
    """Run a bounded request and refuse results delivered after the caller's deadline."""
    end = time.monotonic() + timeout
    if deadline is not None:
        end = min(end, deadline)
    with tempfile.TemporaryFile() as output:
        seconds = end - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("agent operation expired")
        proc = spawn(guarded(argv, seconds), api.project.root, output, api.env(), json.dumps(payload))
        code = proc.wait()
        if code == TIMEOUT_CODE or time.monotonic() >= end:
            raise TimeoutError("agent operation timed out")
        if code:
            raise RuntimeError("agent operation failed")
        output.seek(0)
        return json.load(output)


def guarded(argv, seconds):
    """Run a probe under a watchdog outside the process that requested the measurement."""
    pid = os.getpid()
    return [sys.executable, "-I", str(Path(__file__)), str(pid), birth(pid) or "unknown", str(seconds), *argv]


def watch(parent, seconds, argv):
    # Do not import adapter code here. The guard must survive a blocked Python
    # interpreter as well as an abrupt exit of the runner or offline client.
    deadline = time.monotonic() + seconds
    if os.name == "nt":
        argv = [sys.executable, "-I", str(Path(__file__).with_name("windows_job.py")), *argv]
    with subprocess.Popen(argv, stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr,
                          start_new_session=os.name != "nt") as child:
        while running(parent) and time.monotonic() < deadline:
            try:
                code = child.wait(timeout=.2)
            except subprocess.TimeoutExpired:
                continue
            if os.name == "nt" or not group_alive(child.pid):
                return code
            time.sleep(.1)
        if os.name == "nt":
            child.kill()  # Closing the supervisor's last job handle kills the tree.
        else:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        return TIMEOUT_CODE


if __name__ == "__main__":
    sys.exit(watch({"pid": int(sys.argv[1]), "birth": sys.argv[2]}, float(sys.argv[3]), sys.argv[4:]))
