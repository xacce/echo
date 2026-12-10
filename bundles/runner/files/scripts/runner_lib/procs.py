"""Processes of an agent's session found by their command line: an agent that left the process tree the runner killed
(opencode's launcher on Windows) is still found by its session id and killed."""
import os
import signal
import subprocess

MIN_SESSION = 8  # a shorter session id could match processes it does not name


def with_text(text: str) -> list[int]:
    """Pids of the processes whose command line holds `text`, but this one and the lookup's own."""
    try:
        import psutil
    except ImportError:
        psutil = None
    if psutil is not None:
        found = []
        for p in psutil.process_iter(["pid", "cmdline"]):
            try:
                if text in " ".join(p.info["cmdline"] or []):
                    found.append(p.info["pid"])
            except (psutil.Error, TypeError):
                continue
        return [pid for pid in found if pid != os.getpid()]
    if os.name == "nt":
        query = ("Get-CimInstance Win32_Process -Filter \"CommandLine LIKE '%" + text + "%'\" | "
                 "ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }")
        argv = ["powershell", "-NoProfile", "-NonInteractive", "-Command", query]
    else:
        argv = ["ps", "-eo", "pid=,args="]
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                             errors="replace")
        out, _ = p.communicate(timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return []
    found = []
    for line in out.splitlines():
        pid, _, cmd = line.strip().replace("\t", " ").partition(" ")
        if pid.isdigit() and text in cmd and int(pid) not in (os.getpid(), p.pid):
            found.append(int(pid))
    return found


def kill_session(session: str | None) -> list[int]:
    """Kills every process of the session (with what it started); returns their pids."""
    if not session or len(session) < MIN_SESSION:
        return []
    pids = with_text(session)
    for pid in pids:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True)
        else:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    return pids
