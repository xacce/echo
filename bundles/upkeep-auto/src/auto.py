"""upkeep-auto: the runner service that calls `upkeep run` by itself (runner:services, `upkeep-auto serve`). It knows
nothing about what to check: it calls upkeep and the answer goes, as printed, to the service's log.

- Off (the setting `enabled`, false by default) it does nothing.
- On, one service per clone (the store key `serve`) starts a call `interval` seconds after the last one started, and
  at most `per_day` in any 24 hours (0: no limit). What was checked before, an unfinished chain included, is upkeep's
  to tell.
- A call's start is saved in the clone store `upkeep-auto:runs` before the call: a runner stopped in the middle does
  not call again early. The call it left behind finishes on its own; upkeep keys what it submits and holds its own
  lock, so nothing is made twice.
- A failed call is logged and counts as a call; the next one comes at the next interval. A call running for TIMEOUT
  seconds is stopped with all it started, so a hung one does not end the service's work."""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

from echo import api as echo_api
from echo_ext.agents import client

STORE = "runs"  # unit.json data: the clone's
FILE = "runs.json"  # {started: [iso]}, oldest first: the calls of the last 24 hours and the last one
SERVE = "serve"  # the store's key the running service holds
INTERVAL = 3600  # the setting interval's default
PER_DAY = 4  # the setting per_day's default
DAY = timedelta(hours=24)
OFF = 3600.0  # seconds: the setting enabled is off; the longest single sleep
TIMEOUT = 3600.0  # seconds a call may run


def now() -> datetime:
    return datetime.now(timezone.utc)


def say(text: str) -> None:
    print(f"upkeep-auto {now().isoformat(timespec='seconds')}: {text}", flush=True)


def setting(api, name: str, default: int) -> int:
    value = api.settings.get(name)
    return default if value is None else value


def started(api) -> list[str]:
    path = api.store(STORE).path / FILE
    try:
        stamps = json.loads(path.read_text(encoding="utf-8"))["started"]
        for stamp in stamps:
            datetime.fromisoformat(stamp)
    except FileNotFoundError:
        return []
    except (ValueError, TypeError, KeyError):
        raise echo_api.EchoError(f"{path}: not the calls of upkeep-auto; move it away to start over") from None
    return stamps


def due(api, stamps: list[str], at: datetime) -> float:
    """Seconds before the next call may start (0: now)."""
    interval = setting(api, "interval", INTERVAL)
    limit = setting(api, "per_day", PER_DAY)
    wait = 0.0
    if stamps:
        # never longer than one interval, also after the clock was set back
        wait = min(interval - (at - datetime.fromisoformat(stamps[-1])).total_seconds(), float(interval))
    held = [s for s in stamps if at - datetime.fromisoformat(s) < DAY]
    if limit and len(held) >= limit:
        wait = max(wait, (datetime.fromisoformat(held[-limit]) + DAY - at).total_seconds())
    return max(wait, 0.0)


def call(api) -> None:
    say("upkeep run")
    # The child writes into the service's log itself: nothing to lose or to block on if the service is stopped.
    proc = subprocess.Popen(api.command("upkeep", "run"), cwd=api.project.root, env=api.env(),
                            stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=subprocess.STDOUT)
    try:
        code = proc.wait(TIMEOUT)
    except subprocess.TimeoutExpired:
        client.stop(proc)
        say(f"upkeep run ran {TIMEOUT:g}s: stopped")
        return
    if code:
        say(f"upkeep run failed (exit {code})")


def round_(api) -> float:
    """One round of the service (the caller holds `serve`): a call when one is due. The seconds to wait before the
    next round."""
    at = now()
    stamps = started(api)
    wait = due(api, stamps, at)
    if wait:
        return wait
    held = [s for s in stamps if at - datetime.fromisoformat(s) < DAY]
    api.store(STORE).write(FILE, json.dumps({"started": held + [at.isoformat(timespec="seconds")]}))
    call(api)
    return 0.0


def serve(api) -> int:
    """`upkeep-auto serve`: the runner service."""
    if not api.settings.get("enabled"):
        say("off (the setting enabled): nothing to do")
        while True:
            time.sleep(OFF)
    try:
        with api.store(STORE).lock(key=SERVE, wait=0):
            say(f"pid {os.getpid()}")
            while True:
                try:
                    wait = round_(api)
                except (echo_api.EchoError, OSError) as e:
                    say(str(e))
                    wait = setting(api, "interval", INTERVAL)
                time.sleep(min(wait, OFF))
    except echo_api.Busy:
        say("another one runs in this clone")
        return 1
