"""Services: long processes units keep running beside the runner, contributed to `runner:services`
({"command": "serve", "args": [...]}: a command of the contributing unit). The runner starts each when it starts,
starts one that ended again (at most once a minute) and stops them when it stops; a service's output goes to the
runner's logs, service-<unit>-<id>.log. A service is given a pipe on its stdin with `ECHO_STOP_ON_STDIN=1`: closing
it is the stop request — a service that reads it ends cleanly (writing what it keeps), one that does not is
terminated after `GRACE_SECONDS`; a runner that dies closes the pipe too. Independent work outlives the service. The
broker owns only its quota probes and stops them with itself. Services run on the runner's own set."""
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from echo_ext.agents import client

RESTART_SECONDS = 60
GRACE_SECONDS = 3  # a service asked to stop through its stdin has this long before it is terminated


def broker(api, argv):
    """The runner depends on agents, so the runner contributes its service."""
    from echo_ext.agents.broker import serve
    return serve(api.of("agents"))


@dataclass
class Service:
    name: str
    cmd: list[str]
    proc: subprocess.Popen | None = None
    out: object = None
    began: float = 0.0


def declared(api) -> dict[str, list[str]]:
    """contribution id (unit:id) -> its command line."""
    found = {}
    for cid, s in api.point("runner:services").values():
        unit = cid.split(":", 1)[0]
        found[cid] = api.command(unit, s["command"], s.get("args") or [])
    return found


class Services:
    def __init__(self, api, logs: Path, event):
        self.api, self.logs, self.event = api, logs, event
        self.items = {name: Service(name, cmd) for name, cmd in declared(api).items()}

    def start(self, s: Service) -> None:
        s.out = open(self.logs / f"service-{s.name.replace(':', '-')}.log", "a", encoding="utf-8", errors="replace")
        s.began = time.time()
        try:
            s.proc = subprocess.Popen(s.cmd, stdout=s.out, stderr=subprocess.STDOUT, stdin=subprocess.PIPE,
                                      cwd=self.api.project.root,
                                      env={**self.api.env(), "ECHO_STOP_ON_STDIN": "1"})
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
                self.close(s)
                self.event("service-ended", name=s.name, code=s.proc.returncode)
                s.proc = None
            if time.time() - s.began >= RESTART_SECONDS:
                self.start(s)

    def ask(self, s: Service) -> None:
        """Closes the service's stdin: one that stops on it (`ECHO_STOP_ON_STDIN`) ends by itself within the grace."""
        try:
            s.proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            s.proc.wait(timeout=GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            pass

    @staticmethod
    def close(s: Service) -> None:
        for stream in (s.proc.stdin, s.out):
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    def stop(self) -> None:
        for s in self.items.values():
            if s.proc is None:
                continue
            if s.name == "runner:broker":
                # A probe can still hold the checkout while its guard notices a
                # dead parent. Reap the broker tree before releasing the checkout.
                client.stop(s.proc)
            else:
                self.ask(s)
                if s.proc.poll() is None:
                    s.proc.terminate()
                    try:
                        s.proc.wait(GRACE_SECONDS)
                    except subprocess.TimeoutExpired:
                        s.proc.kill()
                        s.proc.wait()
            self.close(s)
            s.proc = None
            self.event("service-stopped", name=s.name)
