"""CLI discovery and fallback parsing shared with the legacy invocation interface."""
import glob
import os
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path


LIMIT_RE = re.compile(r"hit your (?:\w+[ -])?limit|usage limit|limit reached|rate.?limit|too many requests|\b429\b"
                      r"|quota|insufficient.balance|out of (?:credits|tokens)", re.I)
MONTHS = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                          "nov", "dec"))}


NETWORK_RE = re.compile(r"ECONNRESET|ECONNREFUSED|ETIMEDOUT|EAI_AGAIN|ENOTFOUND|EPIPE|socket hang up|fetch failed"
                        r"|connection (?:reset|refused|closed|error)|network error|timed? ?out|overloaded"
                        r"|\b(?:500|502|503|504|529)\b", re.I)


def network_error(text: str) -> bool:
    """The agent's output ends with a network error (connection reset, timeout, the provider's 5xx): the run broke,
    not the task."""
    return NETWORK_RE.search(text[-2000:]) is not None


def usage_limit(text: str, pause_minutes: float = 15, now: datetime | None = None) -> datetime | None:
    """When an agent's output ends with its account's usage limit: the time the limit resets (UTC), read from the
    message, else `pause_minutes` from now. None when the output says nothing about a limit. Messages: claude
    `You've hit your session limit · resets 2:40pm (Europe/Moscow)`, `... resets Dec 12, 2pm (...)`,
    `Claude AI usage limit reached|<epoch>`; codex `... try again in 1 hour 5 minutes` / `try again at 3:05 PM`;
    opencode: its provider's rate limit or quota error."""
    tail = text[-4000:]
    hit = None
    for hit in LIMIT_RE.finditer(tail):
        pass
    if hit is None:
        return None
    after = tail[hit.start():]
    now = now or datetime.now(timezone.utc)
    m = re.search(r"\|(\d{10})\b", after)
    if m:
        return datetime.fromtimestamp(int(m.group(1)), timezone.utc)
    m = re.search(r"in ((?:\d+\s*(?:days?|d|hours?|h|minutes?|mins?|m|seconds?|secs?|s)\b[\s,and]*)+)", after, re.I)
    if m:
        secs = {"d": 86400, "h": 3600, "m": 60, "s": 1}
        n = sum(int(v) * secs[u[0].lower()] for v, u in re.findall(r"(\d+)\s*([a-z]+)", m.group(1), re.I))
        return now + timedelta(seconds=n)
    m = re.search(r"(?:resets?|again) (?:at |on )?(?:([a-z]{3})[a-z]* (\d{1,2}),? (?:at )?)?(\d{1,2})(?::(\d{2}))?"
                  r"\s*([ap]\.?m\.?)?(?:\s*\(([^)]+)\))?", after, re.I)
    if m:
        mon, day, hour, minute, ampm, zone = m.groups()
        hour, minute = int(hour), int(minute or 0)
        if ampm:
            hour = hour % 12 + (12 if ampm[0].lower() == "p" else 0)
        tz = None
        if zone:
            try:
                from zoneinfo import ZoneInfo
                tz = ZoneInfo(zone.strip())
            except Exception:
                tz = None  # no tz database here (Windows without tzdata): the machine's own zone
        local = now.astimezone(tz) if tz else now.astimezone()
        if hour < 24 and minute < 60:
            at = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if mon and mon.lower() in MONTHS:
                at = at.replace(month=MONTHS[mon.lower()], day=int(day))
                if at <= local:
                    at = at.replace(year=at.year + 1)
            elif at <= local:
                at += timedelta(days=1)
            return at.astimezone(timezone.utc)
    return now + timedelta(minutes=pause_minutes)


APPX = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages"


def appx_roots(family: str) -> list[Path]:
    """The folders of the installed Store packages whose name starts with `family` (Windows): the WindowsApps folder
    itself cannot be listed, the user's package registry names them."""
    import winreg
    roots = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPX) as packages:
            for i in range(winreg.QueryInfoKey(packages)[0]):
                name = winreg.EnumKey(packages, i)
                if name.startswith(family + "_"):
                    with winreg.OpenKey(packages, name) as package:
                        roots.append(Path(winreg.QueryValueEx(package, "PackageRootFolder")[0]))
    except OSError:
        return []
    return roots


def find_exe(name: str, roots=appx_roots) -> str | None:
    """The CLI's path: on PATH, else the newest of where the codex or opencode desktop app keeps it on Windows (the
    codex app updates its own copy in its Store package; an older copy may stay in LOCALAPPDATA)."""
    exe = shutil.which(name)
    if exe or os.name != "nt":
        return exe
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    found = []
    if name == "codex":
        found = glob.glob(str(local / "OpenAI" / "Codex" / "bin" / "*" / "codex.exe"))
        found += [str(p) for r in roots("OpenAI.Codex") if (p := r / "app" / "resources" / "codex.exe").exists()]
    elif name == "opencode":
        found = glob.glob(str(local / "Programs" / "ai.opencode.desktop" / "resources" / "opencode-cli.exe"))
    return max(found, key=os.path.getmtime) if found else None
