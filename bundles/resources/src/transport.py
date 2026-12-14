"""The collector's rendezvous: the machine store's endpoint file and one JSON request and reply per TCP connection.

The store is the machine's (`resources:runtime`), so every project, runner and slot on the machine finds the same
endpoint: `{"version": 1, "pid": ..., "port": ..., "token": ...}`. The token is the point: a stale endpoint whose port
another process took gets no answer it can use, because only the collector can echo the token. The lock, not the file,
decides who serves (spec: the collector takes it before writing anything).
"""
import json
import os
import secrets
import socket
import socketserver

ENDPOINT = "collector.json"
VERSION = 1
LOCAL = "127.0.0.1"
TIMEOUT = 5.0
MAX_FRAME = 4 * 1024 * 1024


class Unavailable(Exception):
    """No collector serves this machine, or the one that does cannot be reached: the caller reports it and its reason."""


def frame(stream) -> dict:
    """One line of JSON: a request or a reply."""
    data = stream.readline(MAX_FRAME + 1)
    if len(data) > MAX_FRAME or not data.endswith(b"\n"):
        raise ValueError("invalid collector frame")
    return json.loads(data)


def send(stream, **fields) -> None:
    stream.write(json.dumps(fields, allow_nan=False).encode() + b"\n")
    stream.flush()


def discover(store) -> dict:
    """The rendezvous of this machine's collector; `Unavailable` with the reason when there is none or it is not one."""
    try:
        address = json.loads((store.path / ENDPOINT).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Unavailable("the collector is not running (a runner on this machine starts it)") from None
    except (OSError, ValueError) as exc:
        raise Unavailable(f"the collector's endpoint is unreadable ({type(exc).__name__})") from None
    if not isinstance(address, dict) or not {"version", "port", "token"} <= set(address):
        raise Unavailable("the collector's endpoint is unreadable (not an endpoint)")
    return address


def read(store, timeout: float = TIMEOUT) -> dict:
    """The collector's current snapshot; `Unavailable` with the reason when there is none."""
    address = discover(store)
    if address["version"] != VERSION:
        raise Unavailable(f"the machine's collector speaks protocol {address['version']}, this echo {VERSION}: "
                          f"stop the machine's runners and start them again")
    try:
        with socket.create_connection((LOCAL, address["port"]), timeout=timeout) as sock, \
                sock.makefile("rwb") as stream:
            send(stream, op="snapshot", token=address["token"])
            answer = frame(stream)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise Unavailable(f"the collector did not answer ({type(exc).__name__})") from None
    if not isinstance(answer, dict) or answer.get("token") != address["token"]:
        raise Unavailable("another process answers on the collector's port")
    snapshot = answer.get("snapshot")
    if not isinstance(snapshot, dict):
        raise Unavailable("the collector has no sample yet")
    return snapshot


class Handler(socketserver.StreamRequestHandler):
    timeout = TIMEOUT

    def handle(self) -> None:
        try:
            request = frame(self.rfile)
            if not isinstance(request, dict) or request.get("token") != self.server.token:
                return  # Not this collector's caller: say nothing.
            if request.get("op") != "snapshot":
                send(self.wfile, error="unknown collector operation")
                return
            send(self.wfile, token=self.server.token, snapshot=self.server.collector.snapshot())
        except (OSError, ValueError, TypeError):
            return  # A caller that went away is not the collector's problem.


class Server(socketserver.ThreadingTCPServer):
    """The endpoint: serve while the block lasts. It is written here, so a caller never finds a half-written one."""

    daemon_threads = True

    def __init__(self, store, collector):
        self.store, self.collector = store, collector
        self.token = secrets.token_hex(16)
        super().__init__((LOCAL, 0), Handler)
        self.timeout = .5  # the leader looks at its runner this often
        store.write(ENDPOINT, json.dumps({"version": VERSION, "pid": os.getpid(), "port": self.server_address[1],
                                          "token": self.token}))
