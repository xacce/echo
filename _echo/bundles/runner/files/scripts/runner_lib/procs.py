"""Processes of an agent's session found by their command line: an agent that left the process tree the runner killed
(opencode's launcher on Windows) is still found by its session id and killed. Only an id the runner put on the command
line is found: claude's and opencode's; codex picks its own id, so a codex process outside the tree is not. A process
is the session's only when the id follows a session flag (`--resume ID`, `--session-id ID`, `--session ID`), the way
the agent's command line carries it: an editor or a shell with the session's transcript path (claude's
~/.claude/projects/.../<session>.jsonl) is not one. Without psutil the lookup is a PowerShell CIM query (Windows) or
`ps`: seconds, so `kill_session_later` runs it in a thread."""
import os
import re
import signal
import subprocess
import threading

MIN_SESSION = 8  # a shorter session id could match processes it does not name
FLAGS = ("--resume", "--session-id", "--session")  # how claude and opencode take a session id


def names_session(cmdline: str, session: str) -> bool:
    """Whether the command line gives `session` to a session flag (as a separate argument or `--flag=ID`)."""
    flags = "|".join(re.escape(f) for f in FLAGS)
    return re.search(rf'(?:^|[\s"])(?:{flags})"?(?:\s+|=)"?{re.escape(session)}"?(?=\s|$)', cmdline) is not None


def of_session(session: str) -> list[int]:
    """Pids of the session's processes (see `names_session`), but this one and the lookup's own."""
    try:
        import psutil
    except ImportError:
        psutil = None
    if psutil is not None:
        found = []
        for p in psutil.process_iter(["pid", "cmdline"]):
            try:
                if names_session(" ".join(p.info["cmdline"] or []), session):
                    found.append(p.info["pid"])
            except (psutil.Error, TypeError):
                continue
        return [pid for pid in found if pid != os.getpid()]
    if os.name == "nt":
        query = ("Get-CimInstance Win32_Process -Filter \"CommandLine LIKE '%" + session + "%'\" | "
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
        if pid.isdigit() and names_session(cmd, session) and int(pid) not in (os.getpid(), p.pid):
            found.append(int(pid))
    return found


def kill_session_later(session: str | None) -> threading.Thread | None:
    """`kill_session` in a thread of its own, returned: the runner's loop does not wait for the lookup, but a resume of
    the same session must (`Runner.start` joins it), or the lookup finds the resumed agent and kills it. Not a daemon:
    the runner's exit waits for it."""
    if not session or len(session) < MIN_SESSION:
        return None
    t = threading.Thread(target=kill_session, args=(session,), name=f"kill {session}")
    t.start()
    return t


def kill_session(session: str | None) -> list[int]:
    """Kills every process of the session (with what it started); returns their pids."""
    if not session or len(session) < MIN_SESSION:
        return []
    pids = of_session(session)
    for pid in pids:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True)
        else:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    return pids
