"""The host: git and the machine's ECHO_HOME."""
import os
import subprocess
from pathlib import Path

from .errors import EchoError


def git(cwd: Path, *args: str, check: bool = True) -> str:
    try:
        r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True)
    except FileNotFoundError:
        raise EchoError("git not found")
    if check and r.returncode != 0:
        raise EchoError(f"git {' '.join(args)}: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout.decode("utf-8", "replace").strip()


def home() -> Path:
    return Path(os.environ.get("ECHO_HOME") or Path.home() / ".echo")


def common_dir(root: Path) -> Path:
    return Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir"))


def git_dir(root: Path) -> Path:
    return Path(git(root, "rev-parse", "--absolute-git-dir"))


def build_roots(common: Path, echo_home: Path) -> list[Path]:
    """Where artifacts are looked for: the machine's store, then the clone's dev builds."""
    return [echo_home / "store", common / "echo" / "build"]


def python_m(module: str) -> list[str]:
    """`python -P -m module`: the current directory never shadows echo's packages (an echo 1 checkout has echo.py)."""
    import sys
    return [sys.executable, "-P", "-m", module]


def python_launcher() -> str:
    """The Python command a generated launcher runs: `python` on Windows (a bare `python3` there is often the
    Store stub), `python3` elsewhere."""
    import sys
    return "python" if sys.platform.startswith("win") else "python3"


def alive(pid: int) -> bool:
    import os
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def active_runs(common: Path) -> list[dict]:
    """The sets running in this clone now (spec/build.md, Running sets); dead entries are dropped."""
    import json
    out = []
    d = common / "echo" / "active"
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if alive(int(rec.get("pid", 0))):
            out.append(rec)
        else:
            try:
                p.unlink()
            except OSError:
                pass
    return out


def remove_tree(path: Path) -> None:
    """Delete a directory, read-only files too (store artifacts are read-only); a missing one is fine."""
    import shutil
    import stat
    import sys

    def again(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)

    if path.exists():
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=again)
        else:
            shutil.rmtree(path, onerror=again)


def at_terminal() -> bool:
    """stdin and stdout are a person's terminal: not a pipe, not a file, not the null device (on Windows `isatty`
    says yes to NUL, so the console mode decides)."""
    import sys
    for f in (sys.stdin, sys.stdout):
        if f is None or not f.isatty():
            return False
        if os.name == "nt":
            import ctypes
            import msvcrt
            try:
                if not ctypes.windll.kernel32.GetConsoleMode(msvcrt.get_osfhandle(f.fileno()),
                                                             ctypes.byref(ctypes.c_uint32())):
                    return False
            except (OSError, ValueError):
                return False
    return True


OWNER_ENV = "ECHO_OWNER"  # "1": an agent the owner told to make one change; never passed on to children


def owner_confirm(lines: list[str]) -> bool:
    """The one gate of a change only the owner makes (echo-install, echo release, problems send): the change is shown;
    at a terminal the owner types `yes`; with ECHO_OWNER=1 (set by an agent only when the owner said so, for that
    command) it goes on and says so; anything else (an agent, a script) is refused."""
    print("\n".join(lines))
    if at_terminal():
        return input("type yes to go on: ").strip() == "yes"
    if os.environ.get(OWNER_ENV) == "1":
        print(f"{OWNER_ENV}=1: the owner said so, going on")
        return True
    raise EchoError("only the owner makes this change: run it in a terminal, or, told by the owner, with "
                    f"{OWNER_ENV}=1 for this command")


def gh_command() -> list[str]:
    """The gh command line: `gh`, or in tests the Python script ECHO_GH names standing in for it."""
    import sys
    fake = os.environ.get("ECHO_GH")
    return [sys.executable, fake] if fake else ["gh"]
