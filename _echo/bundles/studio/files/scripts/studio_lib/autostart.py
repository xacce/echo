"""Studio starts with the user's session, user level only (no admin rights): Windows HKCU Run key, Linux a
systemd user unit (else crontab @reboot), macOS a LaunchAgent. When none works, the next runner start brings
Studio back."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

NAME = "echo-studio"
LABEL = "dev.echo.studio"


def background_python(python: str) -> str:
    """Windows: pythonw.exe next to python.exe, so no console window opens at logon."""
    p = Path(python)
    if os.name == "nt" and p.name.lower() == "python.exe" and (p.parent / "pythonw.exe").exists():
        return str(p.parent / "pythonw.exe")
    return python


def run(*args: str) -> bool:
    try:
        return subprocess.run(list(args), capture_output=True, timeout=30, stdin=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def command(python: str, app: Path) -> list[str]:
    return [python, str(app / "studio.py"), "serve"]


# --- Windows ---

def _win_register(python: str, app: Path) -> bool:
    import winreg
    line = subprocess.list2cmdline(command(python, app))
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                        winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, NAME, 0, winreg.REG_SZ, line)
    return False  # the Run key acts at the next logon; the caller starts Studio now


def _win_remove() -> None:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                            winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, NAME)
    except OSError:
        pass


# --- Linux ---

def _unit_file() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "systemd" / "user" / f"{NAME}.service"


def _systemd() -> bool:
    return bool(shutil.which("systemctl")) and run("systemctl", "--user", "show-environment")


def _linux_register(python: str, app: Path) -> bool:
    if _systemd():
        unit = _unit_file()
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(
            "[Unit]\nDescription=echo studio: every runner on this machine\n\n"
            "[Service]\n"
            f"ExecStart={' '.join(_quote(a) for a in command(python, app))}\n"
            f"WorkingDirectory={app}\n"
            "Restart=on-failure\nRestartSec=5\n"
            "KillMode=process\n"  # runners started from the page outlive a Studio restart
            "\n[Install]\nWantedBy=default.target\n", encoding="utf-8")
        run("systemctl", "--user", "daemon-reload")
        if shutil.which("loginctl"):
            run("loginctl", "enable-linger")  # up after a reboot without a login; refused somewhere: fine
        return run("systemctl", "--user", "enable", NAME) and run("systemctl", "--user", "restart", NAME)
    _cron_register(python, app)
    return False


def _quote(a: str) -> str:
    return f'"{a}"' if any(c in a for c in ' "\\') else a


def _cron_lines() -> list[str] | None:
    if not shutil.which("crontab"):
        return None
    r = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    return r.stdout.splitlines() if r.returncode == 0 else []


def _cron_write(lines: list[str]) -> None:
    subprocess.run(["crontab", "-"], input="".join(x + "\n" for x in lines), text=True, capture_output=True)


def _cron_register(python: str, app: Path) -> None:
    lines = _cron_lines()
    if lines is None:
        return
    import shlex
    entry = f"@reboot {shlex.join(command(python, app))} >/dev/null 2>&1 # {NAME}"
    _cron_write([x for x in lines if not x.endswith(f"# {NAME}")] + [entry])


def _linux_remove() -> None:
    if _systemd() and _unit_file().exists():
        run("systemctl", "--user", "disable", "--now", NAME)
        _unit_file().unlink(missing_ok=True)
        run("systemctl", "--user", "daemon-reload")
    lines = _cron_lines()
    if lines and any(x.endswith(f"# {NAME}") for x in lines):
        _cron_write([x for x in lines if not x.endswith(f"# {NAME}")])


# --- macOS ---

def _plist() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _mac_register(python: str, app: Path) -> bool:
    import plistlib
    p = _plist()
    p.parent.mkdir(parents=True, exist_ok=True)
    run("launchctl", "unload", str(p))
    p.write_bytes(plistlib.dumps({
        "Label": LABEL, "ProgramArguments": command(python, app), "WorkingDirectory": str(app),
        "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False},
        "AbandonProcessGroup": True,  # runners started from the page outlive a Studio restart
        "StandardOutPath": "/dev/null", "StandardErrorPath": "/dev/null"}))
    return run("launchctl", "load", "-w", str(p))


def _mac_remove() -> None:
    if _plist().exists():
        run("launchctl", "unload", "-w", str(_plist()))
        _plist().unlink(missing_ok=True)


def register(python: str, app: Path) -> bool:
    """Writes the autostart entry; True when the service manager has already started Studio.
    ECHO_STUDIO_AUTOSTART=0: none (tests)."""
    if os.environ.get("ECHO_STUDIO_AUTOSTART", "") == "0":
        return False
    try:
        if os.name == "nt":
            return _win_register(python, app)
        if sys.platform == "darwin":
            return _mac_register(python, app)
        return _linux_register(python, app)
    except OSError:
        return False


def remove() -> None:
    if os.name == "nt":
        _win_remove()
    elif sys.platform == "darwin":
        _mac_remove()
    else:
        _linux_remove()
