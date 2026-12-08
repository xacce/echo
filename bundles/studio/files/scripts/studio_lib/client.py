"""Studio from a runner's side: health, beats, and installing or updating Studio when it does not answer."""
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import autostart, paths

BEAT_SECONDS = 10
REVIVE_SECONDS = 300  # a running runner restarts a dead Studio at most this often
LOCK_STALE = 120


def call(path: str, data: dict | None = None, timeout: float = 1.0):
    """GET (data None) or POST JSON to Studio; None when it does not answer."""
    req = urllib.request.Request(f"http://127.0.0.1:{paths.port()}{path}",
                                 data=None if data is None else json.dumps(data).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "Host": f"localhost:{paths.port()}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"null")
    except (OSError, ValueError, urllib.error.URLError):
        return None


def health() -> dict | None:
    h = call("/api/health")
    return h if isinstance(h, dict) else None


def wait_health(seconds: float, version: int | None = None) -> dict | None:
    end = time.time() + seconds
    while time.time() < end:
        h = health()
        if h and (version is None or h.get("version") == version):
            return h
        time.sleep(0.2)
    return None


class Lock:
    """One installer at a time across processes: several runners may start together."""

    def __init__(self, file: Path):
        self.file, self.held = file, False

    def __enter__(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                os.close(os.open(self.file, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                self.held = True
                break
            except FileExistsError:
                try:
                    if time.time() - self.file.stat().st_mtime < LOCK_STALE:
                        break
                    self.file.unlink()
                except OSError:
                    break
        return self

    def __exit__(self, *exc):
        if self.held:
            self.file.unlink(missing_ok=True)


def copy_app(scripts: Path, home: Path) -> Path:
    """The project's Studio code into the user's folder; studio.db stays."""
    app = home / "app"
    if app.exists():
        shutil.rmtree(app, ignore_errors=True)
    app.mkdir(parents=True, exist_ok=True)
    shutil.copy2(scripts / "studio.py", app / "studio.py")
    shutil.copytree(scripts / "studio_lib", app / "studio_lib", ignore=shutil.ignore_patterns("__pycache__"))
    (app / "VERSION").write_text(str(paths.version(scripts)), encoding="utf-8")
    return app


def spawn(python: str, app: Path) -> None:
    """Studio as a process of its own, outliving the runner that starts it."""
    args = [python, str(app / "studio.py"), "serve"]
    if os.name == "nt":
        base = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        for flags in (base | subprocess.CREATE_BREAKAWAY_FROM_JOB, base):  # out of the caller's job, if allowed
            try:
                subprocess.Popen(args, cwd=app, creationflags=flags, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
                return
            except OSError:
                continue
        return
    subprocess.Popen(args, cwd=app, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True)


def install(scripts: Path | None = None, with_autostart: bool = True, force: bool = False) -> str:
    """Brings Studio from `scripts` (the project's _echo/scripts) up to date and running; says what it did."""
    scripts = scripts or paths.LIB.parent
    mine = paths.version(scripts)
    home = paths.home()
    with Lock(home / "install.lock") as lock:
        if not lock.held:
            return "another process is installing Studio"
        h = health()
        if h and h.get("version", 0) >= mine and not force:
            return f"Studio {h.get('version')} runs at {paths.url()}"
        if h:
            call("/api/exit", {})
            end = time.time() + 10
            while health() and time.time() < end:
                time.sleep(0.2)
        app = copy_app(scripts, home)
        python = autostart.background_python(sys.executable)
        started = autostart.register(python, app) if with_autostart else False
        if not started:
            spawn(python, app)
        if not wait_health(15, mine):
            return f"Studio {mine} was installed into {app} but does not answer on port {paths.port()}"
        return f"Studio {mine} {'updated' if h else 'started'} at {paths.url()}"


def ensure(scripts: Path | None = None, force: bool = False) -> str | None:
    """Studio runs and is not older than this project's: installs or updates it. Never raises.
    ECHO_STUDIO=0 turns it off for runners; `force` (a user's command) ignores that."""
    if paths.disabled() and not force:
        return None
    try:
        h = health()
        if h and h.get("version", 0) >= paths.version(scripts or paths.LIB.parent):
            return None
        return install(scripts)
    except Exception as e:  # noqa: BLE001 - a runner never fails because of Studio
        return f"studio: {e}"


class Beacon:
    """A runner's beats to Studio in a thread of its own; a dead Studio is brought back, at most every 5 min."""

    def __init__(self, info, say=None, scripts: Path | None = None, every: float = BEAT_SECONDS):
        self.info, self.say, self.scripts, self.every = info, say or (lambda text: None), scripts, every
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.last_revive = 0.0

    def start(self) -> "Beacon":
        if not paths.disabled():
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
                ok = call("/api/beat", self.payload()) is not None
            except Exception:  # noqa: BLE001
                ok = False
            if not ok and time.time() - self.last_revive > REVIVE_SECONDS:
                self.last_revive = time.time()
                self.revive()
            if self.stopping.wait(self.every):
                return

    def revive(self) -> None:
        msg = ensure(self.scripts)
        if msg:
            self.say(msg)

    def stop(self) -> None:
        if not self.thread.is_alive():
            return
        self.stopping.set()
        self.thread.join(timeout=5)
        try:
            call("/api/beat", self.payload(stopped=True, busy=0))
        except Exception:  # noqa: BLE001
            pass
