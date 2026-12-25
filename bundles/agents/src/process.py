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


def windows_supervisor():
    return [sys.executable, "-I", "-S", str(Path(__file__).with_name("windows_job.py"))]


def contained_argv(argv):
    """On Windows run argv inside a job of its own, so end() takes its whole tree down at once."""
    return [*windows_supervisor(), *argv] if os.name == "nt" else argv


def end(proc):
    """Stop a tree started through contained_argv. `taskkill /T` alone can take seconds."""
    if os.name != "nt":
        return stop(proc)
    proc.kill()  # its only job handle closes with it
    proc.wait()


def spawn(argv, cwd, out, env, stdin, started=None, *, contained=False, stderr=subprocess.STDOUT):
    supervised = os.name == "nt" and not contained and bool(started)
    if supervised:
        argv = [*windows_supervisor(), *argv]
    proc = subprocess.Popen(argv, cwd=cwd, stdout=out, stderr=stderr,
                            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL, env=env,
                            encoding="utf-8", errors="replace", start_new_session=not contained and os.name != "nt")
    if supervised:
        proc.echo_windows_job = True
    elif not contained and os.name != "nt":
        proc.echo_group = proc.pid
    if started:
        try:
            started(proc)
        except BaseException:
            # Registration failed before the caller or feeder took ownership
            # of either pipe. Close both even if stopping the child fails.
            with proc:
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


def birth(pid):
    """None only for a confirmed exit. Never release a place on an access error."""
    if os.name == "nt":
        from .windows_job import birth as windows_birth
        return windows_birth(pid)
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
            proc.echo_group = proc.pid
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


def stop_descendants(pid):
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
                stop_descendants(child)
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def stop(proc):
    pgid = group(proc)
    if proc.poll() is None:
        if os.name == "nt" and getattr(proc, "echo_windows_job", False):
            # The supervisor owns the only kill-on-close job handle. Its exit
            # also stops descendants, even if the CLI has already exited.
            proc.kill()
        elif os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        elif pgid:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            stop_descendants(proc.pid)
        proc.wait()
    elif pgid and os.name != "nt":
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def guarded_json(api, argv, payload, timeout, deadline, cancel=None):
    """Run a bounded request and refuse results delivered after the caller's deadline."""
    until = time.monotonic() + timeout
    if deadline is not None:
        until = min(until, deadline)
    with tempfile.TemporaryFile() as output:
        if time.monotonic() >= until:
            raise TimeoutError("agent operation expired")
        # Only stdout carries the JSON response. A probe or hook may write
        # private diagnostics to stderr even when it succeeds.
        proc = spawn(guarded(argv, until), api.project.root, output, api.env(), json.dumps(payload),
                     stderr=subprocess.DEVNULL)
        while cancel and proc.poll() is None:
            if cancel.wait(.05):
                # The guard's child has a session of its own on POSIX: stop by descent, not by group.
                if os.name == "nt":
                    end(proc)  # the guard is the job's supervisor
                else:
                    stop_descendants(proc.pid)
                    proc.wait()
                raise TimeoutError("agent operation abandoned")
        code = proc.wait()
        if code == TIMEOUT_CODE or time.monotonic() >= until:
            raise TimeoutError("agent operation timed out")
        if code:
            raise RuntimeError("agent operation failed")
        output.seek(0)
        return json.load(output)


def guarded(argv, deadline=None, *, supervise_tree=False):
    """Tie both short probes and long-lived runner clients to the requesting process."""
    pid = os.getpid()
    limits = [str(pid), birth(pid) or "unknown"]
    end = str(deadline if deadline is not None else float("inf"))
    if os.name == "nt":
        # The Windows job already covers descendants in other process groups.
        return [*windows_supervisor(), "--watch", *limits, end, *argv]
    mode = "tree" if supervise_tree else "probe"
    return [sys.executable, "-I", "-S", str(Path(__file__)), *limits, mode, end, *argv]


def watch(parent, deadline, argv, *, supervise_tree):
    if not supervise_tree:
        return supervise(parent, deadline, argv)

    # A CLI may detach from both its process group and its immediate parent.
    # On Linux adopt such children here, in the private runner supervisor.
    if sys.platform == "linux":
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
            raise OSError(ctypes.get_errno(), "cannot supervise detached agent processes")
    cancelled = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: cancelled.set())
    try:
        return supervise(parent, deadline, argv, cancelled)
    finally:
        if sys.platform == "linux":
            # Kill and reap each newly adopted generation. Never match unrelated
            # commands by their arguments or native session name.
            while True:
                try:
                    pid, _ = os.waitpid(-1, os.WNOHANG)
                except ChildProcessError:
                    break
                if not pid:
                    for child in Path("/proc/thread-self/children").read_text().split():
                        stop_descendants(int(child))


def supervise(parent, deadline, argv, cancelled=None):
    if not running(parent) or time.monotonic() >= deadline:
        return TIMEOUT_CODE
    with subprocess.Popen(argv, stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr,
                          start_new_session=True) as child:
        while not (cancelled and cancelled.is_set()) and running(parent) and time.monotonic() < deadline:
            try:
                code = child.wait(timeout=min(.2, max(0, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                continue
            if not group_alive(child.pid):
                return code
            time.sleep(.1)
        try:
            if child.poll() is None:
                stop_descendants(child.pid)
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        return TIMEOUT_CODE


if __name__ == "__main__":
    sys.exit(watch({"pid": int(sys.argv[1]), "birth": sys.argv[2]}, float(sys.argv[4]), sys.argv[5:],
                   supervise_tree=sys.argv[3] == "tree"))
