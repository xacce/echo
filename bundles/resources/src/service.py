"""The machine's collector: one process for every project, runner and slot on the machine, started by a runner.

`resources serve` takes the machine store's `collector` lock: the first to take it serves, the others stand by and
take over when the holder ends (the OS releases the lock with the process). Its runner is its parent, so a runner
that died without stopping its services takes its collector with it. The lock decides who serves, never the endpoint
file: a stale one never grants leadership.

The sampling thread polls once for every reader, at `poll_seconds` while someone reads and at `idle_seconds` when
nobody has for `idle_after` seconds, and publishes every sample whole. A reader gets the last published sample as it
is: it never waits for the next poll, and never for the history write. The writer drains a bounded buffer of samples
into the machine's history store in batches of its own; a buffer that overflows counts what it lost, and every sample
says how much was lost and how much was written.
"""
import collections
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone

from . import api as contract
from . import cpu, proc, transport

STANDBY_SECONDS = 0.5  # a collector without the lock tries it this often
DRAIN_SECONDS = 0.25  # the writer looks for a batch this often while there is none
BATCH = 256  # samples in one history write
JOIN_SECONDS = 5


def serve(api) -> None:
    """Serve this machine or stand by; ends when the runner that started this process ends."""
    store = api.store("runtime")
    parent = {"pid": os.getppid()}
    if parent["pid"] <= 1:  # POSIX hands an orphan to init: no runner started this process
        return
    parent["birth"] = proc.birth(parent["pid"])
    while proc.running(parent):
        try:
            with store.lock(key="collector", wait=0):
                leader(api, parent)
                return
        except api.Busy:
            pass  # Another runner's collector serves this machine.
        if proc.running(parent):
            time.sleep(STANDBY_SECONDS)


def leader(api, parent) -> None:
    """Serve while the parent lives: the sampling thread, the endpoint and the history writer of this machine."""
    collector = Collector(api)
    collector.start()  # the first sample is taken before the endpoint tells anyone about it
    with transport.Server(api.store("runtime"), collector) as server:
        try:
            while proc.running(parent):
                server.handle_request()
        finally:
            collector.stop()
            (server.store.path / transport.ENDPOINT).unlink(missing_ok=True)


class Collector:
    """The sample the machine reads, the poller that takes it and the writer that keeps its history."""

    def __init__(self, api, sources=None, settings=None, sink=None, clock=time.monotonic):
        """`sources`: objects with `sample()` (`cpu.CPU` by default); `sink`: a callable taking a batch of samples
        (the machine's history store by default); `settings`: the unit's, `clock`: monotonic seconds."""
        self.api, self.clock = api, clock
        self.settings = {**api.settings, **(settings or {})}
        self.store = api.store("history")
        self.sources = list(sources if sources is not None else [cpu.CPU(clock=clock)])
        self.sink = sink or Sink(self.store, self.settings["history_bytes"]).write
        self.lock = threading.Lock()
        self.pending = collections.deque(maxlen=self.settings["history_samples"])
        self.published = None
        self.seq = 0
        self.written = 0
        self.lost = 0
        self.last = None
        self.last_read = clock()
        self.stopping = threading.Event()
        self.poller = None
        self.writer = None

    # The reader's side: a published sample, never a lock held by the poller or the writer -------------------

    def snapshot(self) -> dict:
        """The last published sample as it is: no wait for the next poll or for the history write."""
        self.last_read = self.clock()
        return self.published

    def delay(self) -> float:
        """The poll interval of now: the active one while someone reads, the idle one when nobody has for a while."""
        idle = self.clock() - self.last_read > self.settings["idle_after"]
        return self.settings["idle_seconds"] if idle else self.settings["poll_seconds"]

    # The sample --------------------------------------------------------------------------------------------

    def poll(self) -> dict:
        """Take one sample of every source, publish it and buffer it for the history."""
        began = self.clock()
        values, resources, problems = {}, {}, []
        for source in self.sources:
            got = source.sample()
            values.update(got.get("values") or {})
            resources.update(got.get("resources") or {})
            problems += got.get("problems") or []
        interval = None if self.last is None else began - self.last
        collector = {"pid": os.getpid(), "contract": self.api.unit.contract}
        with self.lock:
            if len(self.pending) == self.pending.maxlen:
                self.lost += 1  # this sample's append drops the oldest one
            self.seq += 1
            self.last = began
            sample = contract.document(self.seq, datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                                       interval, collector, values, resources,
                                       {"written": self.written, "buffered": len(self.pending) + 1, "lost": self.lost},
                                       problems)
            self.published = sample
            self.pending.append(sample)
        return sample

    def start(self) -> None:
        """Take the first sample, then poll and write in threads of their own."""
        self.safe_poll()  # the first sample is taken before the endpoint tells anyone about it
        self.poller = threading.Thread(target=self.poll_loop, name="resources-poll", daemon=True)
        self.writer = threading.Thread(target=self.write_loop, name="resources-history", daemon=True)
        self.poller.start()
        self.writer.start()

    def safe_poll(self) -> None:
        """One sample: a source that broke is a diagnostic, never the end of the machine's collector."""
        try:
            self.poll()
        except Exception as exc:  # noqa: BLE001
            print(f"resources: sampling failed ({type(exc).__name__})", file=sys.stderr, flush=True)

    def stop(self) -> None:
        """End both threads; what is still buffered goes to the history once, unless the writer is stuck in it."""
        self.stopping.set()
        for thread in (self.poller, self.writer):
            if thread is not None:
                thread.join(timeout=JOIN_SECONDS)
        if self.writer is None or not self.writer.is_alive():
            while batch := self.take():
                self.write(batch)

    def poll_loop(self) -> None:
        while not self.stopping.wait(self.delay()):
            self.safe_poll()

    # The history -------------------------------------------------------------------------------------------

    def take(self) -> list:
        """Up to BATCH samples off the buffer, oldest first."""
        with self.lock:
            batch = []
            while self.pending and len(batch) < BATCH:
                batch.append(self.pending.popleft())
            return batch

    def write_loop(self) -> None:
        while not self.stopping.is_set():
            batch = self.take()
            if batch:
                self.write(batch)
            else:
                self.stopping.wait(DRAIN_SECONDS)

    def write(self, batch: list) -> None:
        """One batch into the history; what cannot be written is counted lost, never dropped in silence."""
        try:
            self.sink(batch)
        except Exception as exc:  # noqa: BLE001 - a full disk never ends the machine's collector
            with self.lock:
                self.lost += len(batch)
            print(f"resources: history write failed ({type(exc).__name__})", file=sys.stderr, flush=True)
            return
        with self.lock:
            self.written += len(batch)


class Sink:
    """Samples into the machine's history store, one JSON line each: a batch takes the store lock once, and the file
    rotates to one previous at `limit` bytes, so a machine's history never grows without bound."""

    FILE = "samples.jsonl"
    PREVIOUS = "samples.1.jsonl"

    def __init__(self, store, limit: int):
        self.store, self.limit = store, limit

    def write(self, batch: list) -> None:
        with self.store.lock():
            path = self.store.path / self.FILE
            if path.exists() and path.stat().st_size >= self.limit:
                path.replace(self.store.path / self.PREVIOUS)
            with path.open("a", encoding="utf-8") as out:
                for sample in batch:
                    out.write(json.dumps(sample, separators=(",", ":"), ensure_ascii=False) + "\n")
