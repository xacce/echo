"""Broker protocol v2. One authenticated JSON request and reply per TCP connection.

The rendezvous file is private to the machine user. Authenticate both ends before
sending call metadata, even if a stale port has been reused by another process.
"""
import hmac
import json
import secrets
import socket
import socketserver
import time

from . import process
from .machine import DECISIONS, Rejected
from .registry import CONTRACT

ENDPOINT = "broker.json"
LOCAL = "127.0.0.1"
TIMEOUT = 3
MAX_FRAME = 4 * 1024 * 1024


class Incompatible(Rejected):
    """Authenticated peer cannot interpret this client's lifecycle operations."""


class Unavailable(Exception):
    pass


def read(stream):
    data = stream.readline(MAX_FRAME + 1)
    if len(data) > MAX_FRAME or not data.endswith(b"\n"):
        raise ValueError("invalid broker frame")
    return json.loads(data)


def send(stream, **fields):
    stream.write(json.dumps(fields, allow_nan=False).encode() + b"\n")
    stream.flush()


def proof(secret, role, nonce):
    return hmac.digest(bytes.fromhex(secret), f"echo/2/{role}/{nonce}".encode(), "sha256").hex()


def discover(root):
    try:
        return json.loads((root / ENDPOINT).read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise Unavailable(type(exc).__name__) from exc


def exchange(address, request):
    def remaining(timeout):
        deadline = request.get("deadline")
        if deadline is None:
            return timeout
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise Unavailable("broker request deadline exceeded")
        return min(timeout, seconds)

    try:
        if not isinstance(address, dict):
            address = discover(address)
            if address is None:
                return None
        if address["version"] != 2:
            raise Unavailable("incompatible broker version")
        if not process.running(address):
            raise Unavailable("broker stopped")
        secret = address["secret"]
        with socket.create_connection((LOCAL, address["port"]), timeout=remaining(TIMEOUT)) as sock, sock.makefile("rwb") as stream:
            nonce = secrets.token_hex(32)
            send(stream, version=2, nonce=nonce, contract=CONTRACT)
            sock.settimeout(remaining(TIMEOUT))
            hello = read(stream)
            if not hmac.compare_digest(hello["proof"], proof(secret, "server", nonce)):
                raise Unavailable("broker authentication failed")
            if hello.get("contract", 2) != CONTRACT:
                raise Incompatible("incompatible agent broker, update all runners and clients together")
            sock.settimeout(remaining(TIMEOUT))
            send(stream, proof=proof(secret, "client", hello["nonce"]), request=request)
            sock.settimeout(remaining(35 if request["op"] in DECISIONS else TIMEOUT))
            return read(stream)["answer"]
    except Incompatible:
        raise
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        raise Unavailable(type(exc).__name__) from exc


class Handler(socketserver.StreamRequestHandler):
    timeout = TIMEOUT

    def handle(self):
        try:
            hello = read(self.rfile)
            if hello["version"] != 2:
                return
            nonce = secrets.token_hex(32)
            secret = self.server.secret
            send(self.wfile, nonce=nonce, proof=proof(secret, "server", hello["nonce"]), contract=CONTRACT)
            message = read(self.rfile)
            if not hmac.compare_digest(message["proof"], proof(secret, "client", nonce)):
                return
            request = message["request"]
            # V2 treats EOF as permission to fall back to a local writer.
            # Authenticate and return its normal error envelope instead.
            if hello.get("contract", 2) != CONTRACT:
                answer = {"error": "incompatible agents contracts, update all runners and clients together"}
            elif request["op"] == "ping":
                answer = {"pid": self.server.pid}
            else:
                try:
                    answer = self.server.machine.dispatch(request, broker=self.server.pid)
                except Rejected as exc:
                    answer = {"error": str(exc)}
            send(self.wfile, answer=answer)
        except (OSError, ValueError, KeyError, TypeError):
            # A disconnect is safe even after committing. The client owns the receipt.
            return


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, machine, pid):
        self.machine, self.pid = machine, pid
        self.secret = secrets.token_hex(32)
        super().__init__((LOCAL, 0), Handler)
        self.timeout = .5
        machine.store.write(ENDPOINT, json.dumps({"version": 2, "pid": pid, "birth": process.birth(pid),
                                                  "port": self.server_address[1], "secret": self.secret}))
