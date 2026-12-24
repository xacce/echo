"""A process of its own that outlives whoever starts it (`api.detach`): Studio, a background runner. Standard
library only and no imports of echo: the WMI side runs this file as a script.

Windows: an agent's or a terminal's session keeps its processes in a job that kills them all when the session
closes, often with no breakaway allowed. Jobs nest: a breakaway leaves the inner ones that allow it and stops,
without an error, in the first that does not. So a helper breaks away first and is looked at (`_breakaway`). Still in
a job, the process is created by WMI (Win32_Process.Create), outside any job: WMI starts this file under pythonw, and
it starts the real process with the caller's cwd, environment and log. Without WMI it stays in the session's job, out
of the inner ones (a call that ends its own tree does not take it), and the caller is warned.
Whoever starts it may be killed at any moment (a call's timeout): the process is started in one step, never suspended
or waiting for its starter, so it either runs or is not there.
The process gets a console without a window (CREATE_NO_WINDOW), which its console children share; a process with no
console at all (DETACHED_PROCESS) makes every console child of it open a window of its own."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# exits 0 only when WMI answered 0: a CIM error by itself stops nothing and leaves no answer, and $null reads as 0
WMI_CREATE = ("try { $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -ErrorAction Stop -Arguments "
              "@{CommandLine = $env:ECHO_DETACH_COMMAND; CurrentDirectory = $env:ECHO_DETACH_CWD} } "
              "catch { [Console]::Error.WriteLine($_); exit 1 }; "
              "if ($null -ne $r -and $null -ne $r.ReturnValue -and $r.ReturnValue -eq 0) { exit 0 }; exit 1")


def _flags() -> int:
    return subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP


def _in_job(p: subprocess.Popen) -> bool:
    """`p` is in some job, or it cannot be told."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32")
    k.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    inside = wintypes.BOOL()
    return not k.IsProcessInJob(int(p._handle), None, ctypes.byref(inside)) or bool(inside.value)


def _breakaway() -> bool | None:
    """Where a breakaway from here leads: True outside every job, False into a job up the chain that keeps it, None
    nowhere: the caller's own job allows none. Seen on a helper that only waits for the end of its input: this
    process holds the other end, so the helper ends with it, also when it is killed right here."""
    try:
        p = subprocess.Popen([sys.executable, "-I", "-S", "-c", "import sys; sys.stdin.buffer.read()"],
                             stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=_flags() | subprocess.CREATE_BREAKAWAY_FROM_JOB)
    except OSError:
        return None
    try:
        return not _in_job(p)
    finally:
        p.kill()
        p.stdin.close()
        p.wait()


def _popen(args: list[str], cwd: Path, log: Path | None, env: dict | None, flags: int = 0) -> subprocess.Popen:
    out = open(log, "a", encoding="utf-8") if log else subprocess.DEVNULL
    try:
        if os.name == "nt":
            return subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=subprocess.STDOUT, creationflags=_flags() | flags, close_fds=True)
        return subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)
    finally:
        if log:
            out.close()


def _pythonw() -> str:
    p = Path(sys.executable)
    w = p.with_name("pythonw.exe")
    return str(w) if p.name.lower() == "python.exe" and w.exists() else str(p)


def via_wmi(args: list[str], cwd: Path, log: Path | None, env: dict) -> bool:
    """Starts `args` through WMI and this file as the launcher; False when WMI refuses or is not there."""
    fd, spec = tempfile.mkstemp(prefix="echo-detach-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"args": args, "cwd": str(cwd), "log": str(log) if log else None, "env": env}, f)
    command = subprocess.list2cmdline([_pythonw(), "-I", str(Path(__file__).resolve()), spec])
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", WMI_CREATE],
                           env={**os.environ, "ECHO_DETACH_COMMAND": command, "ECHO_DETACH_CWD": str(cwd)},
                           capture_output=True, timeout=30, stdin=subprocess.DEVNULL, creationflags=_flags())
        ok = r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    if not ok:
        Path(spec).unlink(missing_ok=True)
    return ok


def start(args: list[str], cwd: Path, log: Path | None = None, env: dict | None = None) -> str:
    """Starts `args` in `cwd`, output appended to `log` (none: dropped), with `env` (None: os.environ).
    Returns "" or a warning to show: the process could not leave the caller's job and dies with its session."""
    env = dict(os.environ if env is None else env)
    if os.name != "nt":
        _popen(args, cwd, log, env)
        return ""
    outside = _breakaway()
    if not outside and via_wmi(args, cwd, log, env):
        return ""
    _popen(args, cwd, log, env, 0 if outside is None else subprocess.CREATE_BREAKAWAY_FROM_JOB)
    if outside:
        return ""
    return (f"warning: {Path(args[1]).name if len(args) > 1 else args[0]} could not leave the job of this session "
            "(no breakaway, no WMI): it dies with the session")


def launch(spec: Path) -> None:
    """The WMI side: starts what `spec` holds, then deletes it."""
    s = json.loads(spec.read_text(encoding="utf-8"))
    spec.unlink(missing_ok=True)
    _popen(s["args"], Path(s["cwd"]), Path(s["log"]) if s["log"] else None, s["env"])


if __name__ == "__main__":
    launch(Path(sys.argv[1]))
