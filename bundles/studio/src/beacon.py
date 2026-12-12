"""Studio from a runner's side (exported): does it answer, beats, starting it when it does not.

Studio runs from the store, the set of whoever started it. A running Studio is kept while its contract (`api` of
the unit) is not older than the caller's: two projects on different sets of one contract never replace each other's
Studio; `studio start --force` does."""
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import autostart

BEAT_SECONDS = 10
REVIVE_SECONDS = 300  # a running runner starts a dead Studio at most this often
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # Studio is on this machine: never a proxy


def port(api) -> int:
    return api.of("studio").settings["port"]


def url(api) -> str:
    return f"http://echo.localhost:{port(api)}"


def call(api, path: str, data: dict | None = None, timeout: float = 1.0):
    """GET (data None) or POST JSON to Studio; None when it does not answer."""
    req = urllib.request.Request(f"http://127.0.0.1:{port(api)}{path}",
                                 data=None if data is None else json.dumps(data).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "Host": f"localhost:{port(api)}"})
    try:
        with LOCAL.open(req, timeout=timeout) as r:
            return json.loads(r.read() or b"null")
    except (OSError, ValueError, urllib.error.URLError):
        return None


def health(api) -> dict | None:
    h = call(api, "/api/health")
    return h if isinstance(h, dict) else None


def contract(h: dict | None) -> int:
    """The contract of a Studio that answers; 0 for one from before units (it is replaced)."""
    c = (h or {}).get("contract")
    return c if isinstance(c, int) else 0


def wait(api, seconds: float, up: bool, min_contract: int = 0) -> dict | None:
    """Until Studio answers with at least `min_contract` (up) or stops answering (not up)."""
    end = time.time() + seconds
    while True:
        h = health(api)
        if (h is not None and contract(h) >= min_contract) if up else h is None:
            return h
        if time.time() >= end:
            return None if up else h
        time.sleep(0.2)


def serve_argv(api, python: str) -> list[str]:
    """`studio serve` through the project's client: the autostart entry starts the set the project pins."""
    return [python, str(api.project.root / "_echo" / "client" / "echo.py"), "studio", "serve"]


def start(api, force: bool = False) -> str:
    """Studio runs with a contract not older than this one's (`force`: replaced anyway); says what it did."""
    api = api.of("studio")  # a runner calls it: Studio's own stores, settings and contract
    mine = api.unit.contract
    with api.store("runners").lock():  # several runners start together: one starts Studio, the others see it
        h = health(api)
        if h and contract(h) >= mine and not force:
            return f"Studio runs at {url(api)}"
        if h:
            call(api, "/api/exit", {})
            if wait(api, 10, up=False):
                return f"Studio at {url(api)} does not exit; stop it and run `studio start` again"
        log = api.store("log").path / "studio.log"
        started = False
        if api.settings["autostart"]:
            started = autostart.register(serve_argv(api, autostart.background_python(api.python())), api.project.root)
        note = "" if started else api.detach(serve_argv(api, api.python()), log=log)
        note = f"; {note}" if note else ""
        if not wait(api, 15, up=True, min_contract=mine):
            return f"Studio was started but does not answer on port {port(api)}{note}; its output: {log}"
        return f"Studio {'replaced' if h else 'started'} at {url(api)}{note}"


def ensure(api) -> str | None:
    """For runners: Studio runs, not older than this one; None when nothing was done. Never raises.
    The machine setting `enabled: false` leaves Studio alone."""
    api = api.of("studio")
    if not api.settings["enabled"]:
        return None
    try:
        if contract(health(api)) >= api.unit.contract:
            return None
        return start(api)
    except Exception as e:  # noqa: BLE001 - a runner never fails because of Studio
        return f"studio: {e}"


class Beacon:
    """A runner's beats to Studio in a thread of its own; a dead Studio is brought back, at most every 5 min.
    `info()`: the runner's fields (root, name, started, threads, busy, version)."""

    def __init__(self, api, info, say=None, every: float = BEAT_SECONDS):
        self.api, self.info, self.say, self.every = api.of("studio"), info, say or (lambda text: None), every
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.last_revive = 0.0

    def start(self) -> "Beacon":
        if self.api.settings["enabled"]:
            self.thread.start()
        return self

    def payload(self, **extra) -> dict:
        return {"host": socket.gethostname(), "pid": os.getpid(), "python": sys.executable,
                "path": os.environ.get("PATH", ""), **self.info(), **extra}

    def loop(self) -> None:
        self.last_revive = time.time()
        self.revive()
        while True:
            try:
                ok = call(self.api, "/api/beat", self.payload()) is not None
            except Exception:  # noqa: BLE001
                ok = False
            if not ok and time.time() - self.last_revive > REVIVE_SECONDS:
                self.last_revive = time.time()
                self.revive()
            if self.stopping.wait(self.every):
                return

    def revive(self) -> None:
        msg = ensure(self.api)
        if msg:
            self.say(msg)

    def stop(self) -> None:
        if not self.thread.is_alive():
            return
        self.stopping.set()
        self.thread.join(timeout=5)
        try:
            call(self.api, "/api/beat", self.payload(stopped=True, busy=0))
        except Exception:  # noqa: BLE001
            pass


def client_of(root: str | Path) -> Path:
    """The echo client of a project: Studio runs every project's command through it."""
    return Path(root) / "_echo" / "client" / "echo.py"
