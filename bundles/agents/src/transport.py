"""Broker protocol v1. One authenticated JSON request and reply per TCP connection.

The rendezvous file is private to the machine user. Authenticate both ends before
sending call metadata, even if a stale port has been reused by another process.
"""
import hmac
import json
import secrets
import socket
import socketserver

from . import process

ENDPOINT = "broker.json"
LOCAL = "127.0.0.1"
TIMEOUT = 3
MAX_FRAME = 4 * 1024 * 1024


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
    return hmac.digest(bytes.fromhex(secret), f"echo/1/{role}/{nonce}".encode(), "sha256").hex()


def exchange(root, request):
    try:
        try:
            address = json.loads((root / ENDPOINT).read_bytes())
        except FileNotFoundError:
            return None
        if address["version"] != 1:
            raise Unavailable("incompatible broker version")
        if not process.running(address):
            raise Unavailable("broker stopped")
        secret = address["secret"]
        with socket.create_connection((LOCAL, address["port"]), timeout=TIMEOUT) as sock, sock.makefile("rwb") as stream:
            nonce = secrets.token_hex(32)
            send(stream, version=1, nonce=nonce)
            hello = read(stream)
            if not hmac.compare_digest(hello["proof"], proof(secret, "server", nonce)):
                raise Unavailable("broker authentication failed")
            send(stream, proof=proof(secret, "client", hello["nonce"]), request=request)
            return read(stream)["answer"]
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        raise Unavailable(type(exc).__name__) from exc


class Handler(socketserver.StreamRequestHandler):
    timeout = TIMEOUT

    def handle(self):
        try:
            hello = read(self.rfile)
            if hello["version"] != 1:
                return
            nonce = secrets.token_hex(32)
            secret = self.server.secret
            send(self.wfile, nonce=nonce, proof=proof(secret, "server", hello["nonce"]))
            message = read(self.rfile)
            if not hmac.compare_digest(message["proof"], proof(secret, "client", nonce)):
                return
            request = message["request"]
            if request["op"] == "ping":
                answer = {"pid": self.server.pid}
            elif request["op"] in ("admit", "reserve"):
                answer = self.server.machine.decide(request, broker=self.server.pid)
            else:
                answer = {"error": "unknown broker operation"}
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
        machine.store.write(ENDPOINT, json.dumps({"version": 1, "pid": pid, "birth": process.birth(pid),
                                                  "port": self.server_address[1], "secret": self.secret}))
