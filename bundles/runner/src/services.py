"""Services: long processes units keep running beside the runner, contributed to `runner:services`
({"command": "serve", "args": [...], "stop": "stdin"}: a command of the contributing unit). The runner starts each
when it starts, starts one that ended again (at most once a minute) and stops them when it stops; a service's output
goes to the runner's logs, service-<unit>-<id>.log. A service gets an empty stdin; one that opts in with
`stop: stdin` gets a pipe on it with `ECHO_STOP_ON_STDIN=1`, and the runner closes that pipe when it stops it: the
service ends cleanly within `GRACE_SECONDS`, or it is terminated. A runner that dies closes the pipe too. Stopping
shares one `STOP_SECONDS` budget — a service that ignores the request, or handles SIGTERM slowly, is terminated and
killed within it. Independent work outlives the service. The broker owns only its quota probes and stops them with
itself. Services run on the runner's own set."""
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from echo_ext.agents import client

RESTART_SECONDS = 60
GRACE_SECONDS = 3  # a service that opted into the stdin stop has this long to end by itself
STOP_SECONDS = 10  # the whole stop: after this, whatever still runs is killed


def broker(api, argv):
    """The runner depends on agents, so the runner contributes its service."""
    from echo_ext.agents.broker import serve
    return serve(api.of("agents"))


@dataclass
class Service:
    name: str
    cmd: list[str]
    stop: str | None = None
    proc: subprocess.Popen | None = None
    out: object = None
    began: float = 0.0


def declared(api) -> dict[str, Service]:
    """contribution id (unit:id) -> its service: the command line on this set, and how it is asked to stop."""
    found = {}
    for cid, s in api.point("runner:services").values():
        unit = cid.split(":", 1)[0]
        found[cid] = Service(cid, api.command(unit, s["command"], s.get("args") or []), s.get("stop"))
    return found


class Services:
    def __init__(self, api, logs: Path, event):
        self.api, self.logs, self.event = api, logs, event
        self.items = declared(api)

    def start(self, s: Service) -> None:
        s.out = open(self.logs / f"service-{s.name.replace(':', '-')}.log", "a", encoding="utf-8", errors="replace")
        s.began = time.time()
        env = self.api.env()
        if s.stop == "stdin":
            env = {**env, "ECHO_STOP_ON_STDIN": "1"}
        try:
            s.proc = subprocess.Popen(s.cmd, stdout=s.out, stderr=subprocess.STDOUT,
                                      stdin=subprocess.PIPE if s.stop == "stdin" else subprocess.DEVNULL,
                                      cwd=self.api.project.root, env=env)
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

    def stop(self) -> None:
        deadline = time.monotonic() + STOP_SECONDS
        for s in self.items.values():
            if s.proc is None:
                continue
            if s.name == "runner:broker":
                # A probe can still hold the checkout while its guard notices a
                # dead parent. Reap the broker tree before releasing the checkout.
                client.stop(s.proc)
            else:
                self.end(s, deadline)
            self.close(s)
            s.proc = None
            self.event("service-stopped", name=s.name)

    def end(self, s: Service, deadline: float) -> None:
        """Ask the service to stop the way it opted into, then terminate it; all stops share the one budget."""
        if s.stop == "stdin" and s.proc.poll() is None:
            try:
                s.proc.stdin.close()  # the stop request: the service ends by itself within the grace
            except (OSError, ValueError):
                pass
            self.wait(s.proc, min(GRACE_SECONDS, max(0.0, deadline - time.monotonic())))
        if s.proc.poll() is None:
            s.proc.terminate()
            self.wait(s.proc, max(0.0, deadline - time.monotonic()))
        if s.proc.poll() is None:
            s.proc.kill()
            s.proc.wait()

    @staticmethod
    def wait(proc, seconds: float) -> None:
        """Wait up to `seconds` (none when the budget is spent) for the process to end; Timeout says it did not."""
        try:
            proc.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            pass

    @staticmethod
    def close(s: Service) -> None:
        for stream in (s.proc.stdin, s.out):
            if stream is None:
                continue
            try:
                stream.close()
            except (OSError, ValueError):
                pass
