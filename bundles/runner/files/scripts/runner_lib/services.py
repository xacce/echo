"""Services: long processes a bundle keeps running beside the runner, declared in _echo/scripts/services.d/*.json as
{"NAME": {"script": "scripts/x.py", "args": ["serve"]}}. The runner starts each when it starts, starts one that ended
again (at most once a minute), and stops them when it stops; a service's output goes to
_echo/tasks/runs/service-NAME.log. Only the service itself is stopped: what it started finishes on its own."""
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

RESTART_SECONDS = 60


@dataclass
class Service:
    name: str
    cmd: list[str]
    proc: subprocess.Popen | None = None
    out: object = None
    began: float = 0.0


def declared(echo: Path) -> dict[str, list[str]]:
    """NAME -> its command line, from services.d; a file that is not such JSON is skipped."""
    found = {}
    folder = echo / "scripts" / "services.d"
    for f in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            items = json.loads(f.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        for name, s in items.items() if isinstance(items, dict) else ():
            if isinstance(s, dict) and isinstance(s.get("script"), str):
                found[name] = [sys.executable, str(echo / s["script"]), *map(str, s.get("args") or [])]
    return found


class Services:
    def __init__(self, root: Path, echo: Path, logs: Path, env: dict, event):
        self.root, self.logs, self.env, self.event = root, logs, env, event
        self.items = {name: Service(name, cmd) for name, cmd in declared(echo).items()}

    def start(self, s: Service) -> None:
        s.out = open(self.logs / f"service-{s.name}.log", "a", encoding="utf-8", errors="replace")
        s.began = time.time()
        try:
            s.proc = subprocess.Popen(s.cmd, stdout=s.out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                      cwd=self.root, env=self.env)
        except OSError as e:
            s.out.close()
            s.proc = None
            self.event("service-failed", name=s.name, error=str(e))
            return
        self.event("service-started", name=s.name, pid=s.proc.pid)

    def check(self) -> None:
        """Starts the services not running: at the first call all, later one that ended, a minute after its start."""
        for s in self.items.values():
            if s.proc is not None and s.proc.poll() is None:
                continue
            if s.proc is not None:
                s.out.close()
                self.event("service-ended", name=s.name, code=s.proc.returncode)
                s.proc = None
            if time.time() - s.began >= RESTART_SECONDS:
                self.start(s)

    def stop(self) -> None:
        for s in self.items.values():
            if s.proc is None:
                continue
            if s.proc.poll() is None:
                s.proc.terminate()
                try:
                    s.proc.wait(10)
                except subprocess.TimeoutExpired:
                    s.proc.kill()
            s.out.close()
            s.proc = None
            self.event("service-stopped", name=s.name)

