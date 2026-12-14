"""Client end of the broker protocol. Only local execution opens the calls store."""
import os
import threading
import time
import uuid
from contextlib import contextmanager

from . import process, selection, transport
from .machine import LEASE_SECONDS, Machine, Rejected
from .registry import CONTRACT

DISCOVERY_INTERVAL = 1


class Channel:
    def __init__(self, api, info):
        self.api = api
        self.info = info
        self.lock = threading.Lock()
        self.root = api.machine / "state" / "agents" / "calls"
        self.local = None
        self.address = None
        self.failure = None
        try:
            self.address = transport.discover(self.root)
        except transport.Unavailable as exc:
            self.fallback(exc)
        if not self.address and not self.local:
            self.fallback()

    def fallback(self, error=None):
        self.local = Machine(self.api)
        self.discover_after = time.monotonic() + DISCOVERY_INTERVAL
        if error:
            self.failure = str(error)

    def reconnect(self):
        if not self.local or time.monotonic() < self.discover_after:
            return
        try:
            address = transport.discover(self.root)
            if not isinstance(address, dict) or not address.get("pid"):
                return
            pong = transport.exchange(address, {"op": "ping"})
        except transport.Unavailable:
            return
        finally:
            self.discover_after = time.monotonic() + DISCOVERY_INTERVAL
        if isinstance(pong, dict) and pong.get("pid") == address["pid"]:
            self.address, self.local = address, None

    def snapshot(self):
        with self.lock:
            self.reconnect()
            return self.local.snapshot() if self.local else None

    def send(self, op, *, prepared=None, **fields):
        request = {"op": op, "info": self.info, **fields}
        # A renewal must not switch transports under another message.
        with self.lock:
            self.reconnect()
            if not self.local and prepared and prepared.previous is not None:
                # The leader appeared during offline preparation. Drop local quota
                # observations (including failures) and send only fresh identity checks.
                return {"retry": True}
            answer = self.exchange(request, prepared)
        if "error" in answer:
            raise Rejected(answer["error"])
        return answer

    def exchange(self, request, prepared):
        if not self.local:
            try:
                return transport.exchange(self.address, request)
            except transport.Unavailable as exc:
                try:
                    replacement = transport.discover(self.root)
                    if replacement and replacement != self.address:
                        self.address = replacement
                        return transport.exchange(replacement, request)
                except transport.Unavailable as retry:
                    exc = retry
                self.fallback(exc)
        local = prepared if prepared and prepared.previous is not None else None
        answer = self.local.dispatch(request, prepared=local)
        if self.failure:
            with self.local.store.lock():
                self.local.event("broker_unavailable", **self.info, reason=self.failure)
                self.failure = None
        return answer

    def event(self, event, **fields):
        self.send("event", event=event, id=uuid.uuid4().hex, fields=fields,
                  until=selection.retry_time(selection.now(), 60))

    def decide(self, op, prepared, job, *, source=None, key=None, reservation=None, session=None, redirect=None):
        pid = os.getpid()
        answer = self.send(op, prepared=prepared, id=uuid.uuid4().hex,
                           until=selection.retry_time(selection.now(), 60),
                           client={"pid": pid, "birth": process.birth(pid)}, key=key,
                           contract=CONTRACT, settings=prepared.registry.settings_id,
                           version=prepared.registry.version, facts=prepared.facts(),
                           filters=selection.filters(job), source=source, reservation=reservation,
                           resume=session["call"] if session else None, redirect=redirect,
                           log=job.get("log"), prompt_file=job.get("prompt_file"))
        grant = answer.get("reservation")
        if grant and selection.timestamp(grant["expires_at"]) <= selection.now():
            raise Rejected("reservation expired before delivery")
        return answer

    def renew(self, key, stop):
        while not stop.wait(LEASE_SECONDS / 3):
            try:
                self.send("renew", key=key)
            except (OSError, Rejected, self.api.EchoError):
                return  # The registered child still protects its place until it exits.

    @contextmanager
    def lease(self, key):
        stop = threading.Event()
        worker = threading.Thread(target=self.renew, args=(key, stop), daemon=True)
        worker.start()
        try:
            yield
        finally:
            stop.set()
            worker.join()
            self.send("close", key=key)
