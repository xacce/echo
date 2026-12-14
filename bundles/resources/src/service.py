"""The machine's collector: one process for every project, runner and slot on the machine, started by a runner.

`resources serve` takes the machine store's `collector` lock: the first to take it serves, the others stand by and
take over when the holder ends (the OS releases the lock with the process). Its runner is its parent, so a runner
that died without stopping its services takes its collector with it; a SIGTERM (the runner's normal stop on POSIX)
ends it cleanly too. The lock decides who serves, never the endpoint file: a stale one never grants leadership, and a
reader told an endpoint whose process is gone knows the collector is not running.

The collector's settings are the machine's: the unit's defaults and `ECHO_HOME/settings.json`, never the local
`configure` of the project whose runner started it — it serves every project on the machine, and which runner won the
lock must not change how the machine is sampled.

The sampling thread polls once for every reader, at `poll_seconds` while someone reads and at `idle_seconds` when
nobody has for `idle_after` seconds, and publishes every sample whole. A source that breaks loses only its own
values: they stay as the last ones it measured, marked `stale` with the reason, and the other sources are sampled as
usual. A reader gets the last published sample as it is: it never waits for the next poll, and never for the history
write. The writer drains a bounded buffer of samples into the machine's history store in batches of its own, between
a `start` record that opens the collector's epoch and an `end` record that closes it on a clean stop; a buffer that
overflows or a write that fails counts what it lost, and every sample says how much was lost and how much was
written. The history is scratch; the rendezvous store (`runtime`) is not, so a format change never removes a live
collector's lock or endpoint.
"""
import collections
import json
import math
import os
import secrets
import signal
import sys
import threading
import time
from datetime import datetime, timezone

from . import api as contract
from . import cpu, proc, transport

STANDBY_SECONDS = 0.5  # a collector without the lock tries it this often
DRAIN_SECONDS = 0.25  # the writer looks for a batch this often while there is none
BATCH = 256  # samples in one history write
JOIN_SECONDS = 2  # the whole budget a stop gives its threads, not each of them

DEFAULTS = {"poll_seconds": 1, "idle_seconds": 10, "idle_after": 60, "history_samples": 600, "history_bytes": 8388608}


def now_iso() -> str:
    """The wall clock of a record, in UTC to the millisecond."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def settings_of(api) -> dict:
    """The collector's settings: the unit's defaults and the machine's `ECHO_HOME/settings.json`. A project's local
    `configure` is not the machine's to change: the collector serves every project on the machine."""
    settings = dict(DEFAULTS)
    path = api.machine / "settings.json"
    try:
        stored = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return settings
    except (OSError, ValueError) as exc:
        raise api.EchoError(f"{path}: {type(exc).__name__}") from None
    table = stored.get("resources") if isinstance(stored, dict) else None
    if table is None:
        return settings
    if not isinstance(table, dict):
        raise api.EchoError(f"{path}: resources: not a table of settings")
    for key, value in table.items():
        if key in DEFAULTS:
            settings[key] = _setting(api, path, key, value)
    return settings


def _setting(api, path, key: str, value):
    """One machine setting checked against what the unit's schema allows."""
    number = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if key in ("poll_seconds", "idle_seconds"):
        ok = number and value > 0
    elif key == "idle_after":
        ok = number and value >= 0
    elif key == "history_samples":
        ok = number and isinstance(value, int) and value >= 1
    else:  # history_bytes
        ok = number and isinstance(value, int) and value >= 1024
    if not ok:
        raise api.EchoError(f"{path}: resources: bad {key}: {value!r}")
    return value


def _terminate(signum, frame) -> None:
    """SIGTERM: end through the same finally that ends the collector when its runner is gone (POSIX)."""
    raise SystemExit(0)


def serve(api) -> None:
    """Serve this machine or stand by; ends when the runner that started this process ends."""
    store = api.store("runtime")
    parent = {"pid": os.getppid()}
    if parent["pid"] <= 1:  # POSIX hands an orphan to init: no runner started this process
        return
    parent["birth"] = proc.birth(parent["pid"])
    mine = settings_of(api)
    local = sorted(key for key in DEFAULTS if api.settings.get(key) != mine[key])
    if local:
        print(f"resources: the machine's collector ignores the local configure of {', '.join(local)}: its settings "
              f"are the machine's ({api.machine / 'settings.json'})", file=sys.stderr, flush=True)
    if hasattr(signal, "SIGTERM") and threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _terminate)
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
    try:
        with transport.Server(api.store("runtime"), collector) as server:
            try:
                while proc.running(parent):
                    server.handle_request()
            finally:
                (server.store.path / transport.ENDPOINT).unlink(missing_ok=True)
    finally:
        collector.stop()


class Collector:
    """The sample the machine reads, the poller that takes it and the writer that keeps its history."""

    def __init__(self, api, sources=None, settings=None, sink=None, clock=time.monotonic):
        """`sources`: objects with `sample()`, and `name` and `metrics` (name -> unit) for a source that may break;
        `sink`: a callable taking a batch of history records (the machine's history store by default);
        `settings`: over the machine's, for a test; `clock`: monotonic seconds."""
        self.api, self.clock = api, clock
        self.settings = {**settings_of(api), **(settings or {})}
        self.store = api.store("history")
        self.sources = list(sources if sources is not None else [cpu.CPU(clock=clock)])
        self.sink = sink or Sink(self.store, self.settings["history_bytes"]).write
        self.epoch = secrets.token_hex(8)
        self.identity = {"pid": os.getpid(), "birth": proc.birth(os.getpid()), "epoch": self.epoch,
                         "unit_api": api.unit.contract}
        self.lock = threading.Lock()
        self.pending = collections.deque(maxlen=self.settings["history_samples"])
        self.published = None
        self.seq = 0
        self.written = 0
        self.lost = 0
        self.last = None
        self.last_read = clock()
        self.known = {}  # name -> the last record a source measured ok: what a source that breaks keeps as `stale`
        self.started = False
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
            name = getattr(source, "name", type(source).__name__)
            metrics = getattr(source, "metrics", {}) or {}
            try:
                got = source.sample()
            except Exception as exc:  # noqa: BLE001 - one source's fault never takes the others' measurements
                why = f"the source failed ({type(exc).__name__})"
                problems.append(f"{name}: {why}")
                values.update(self.broken(metrics, why))
                continue
            if not isinstance(got, dict):
                problems.append(f"{name}: the source gave no sample")
                values.update(self.broken(metrics, "the source gave no sample"))
                continue
            for section, target in (("values", values), ("resources", resources)):
                found = got.get(section)
                if found is None:
                    continue
                if isinstance(found, dict):
                    target.update(found)
                else:
                    problems.append(f"{name}: its {section} are not a table of records")
                    if section == "values":
                        values.update(self.broken(metrics, f"the source's {section} are not a table of records"))
            if isinstance(got.get("problems"), list):
                problems += [str(problem) for problem in got["problems"]]
        interval = None if self.last is None else began - self.last
        with self.lock:
            if len(self.pending) == self.pending.maxlen:
                self.lost += 1  # this sample's append drops the oldest one
            self.seq += 1
            self.last = began
            sample = contract.document(self.seq, now_iso(), interval, self.identity, values, resources,
                                       {"written": self.written, "lost": self.lost,
                                        "buffered": min(len(self.pending) + 1, self.pending.maxlen)},
                                       problems)
            self.published = sample
            self.pending.append(sample)
        for name, record in sample["values"].items():
            if record["quality"] == "ok":
                self.known[name] = record
        return sample

    def broken(self, metrics: dict, why: str) -> dict:
        """A source's values when it did not answer: the last ones it measured, marked `stale`, or missing."""
        out = {}
        for name, unit in (metrics or {}).items():
            known = self.known.get(name)
            if known is not None and known.get("value") is not None:
                out[name] = contract.stale(known["value"], known.get("unit", unit), source=known.get("source", ""),
                                           reason=why)
            else:
                out[name] = contract.missing(unit, reason=why)
        return out

    def start(self) -> None:
        """Take the first sample, then poll and write in threads of their own."""
        self.started = True
        self.safe_poll()  # the first sample is taken before the endpoint tells anyone about it
        self.poller = threading.Thread(target=self.poll_loop, name="resources-poll", daemon=True)
        self.writer = threading.Thread(target=self.write_loop, name="resources-history", daemon=True)
        self.poller.start()
        self.writer.start()

    def safe_poll(self) -> None:
        """One sample: a failure is a diagnostic, never the end of the machine's collector."""
        try:
            self.poll()
        except Exception as exc:  # noqa: BLE001
            print(f"resources: sampling failed ({type(exc).__name__})", file=sys.stderr, flush=True)

    def stop(self) -> None:
        """End both threads within one budget; what is still buffered goes to the history once and the epoch is
        closed, unless the writer is stuck in it."""
        self.stopping.set()
        deadline = time.monotonic() + JOIN_SECONDS
        for thread in (self.poller, self.writer):
            if thread is not None:
                thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if self.writer is None or not self.writer.is_alive():
            while batch := self.take():
                self.write(batch)
            if self.started:
                self.write([self.marker("end")])

    def poll_loop(self) -> None:
        while not self.stopping.wait(self.delay()):
            self.safe_poll()

    # The history -------------------------------------------------------------------------------------------

    def marker(self, event: str) -> dict:
        """A history record that is not a sample: an epoch opens the history, and closes it when it stops cleanly."""
        record = {"event": event, "epoch": self.epoch, "at": now_iso(), "collector": self.identity}
        if event == "end":
            record["samples"] = self.seq
            record["stats"] = {"written": self.written, "lost": self.lost}
        return record

    def take(self) -> list:
        """Up to BATCH records off the buffer, oldest first."""
        with self.lock:
            batch = []
            while self.pending and len(batch) < BATCH:
                batch.append(self.pending.popleft())
            return batch

    def write_loop(self) -> None:
        self.write([self.marker("start")])
        while not self.stopping.is_set():
            batch = self.take()
            if batch:
                self.write(batch)
            else:
                self.stopping.wait(DRAIN_SECONDS)

    def write(self, batch: list) -> None:
        """One batch into the history; samples that cannot be written are counted lost, never dropped in silence."""
        samples = sum(1 for record in batch if "seq" in record)
        try:
            self.sink(batch)
        except Exception as exc:  # noqa: BLE001 - a full disk never ends the machine's collector
            with self.lock:
                self.lost += samples
            print(f"resources: history write failed ({type(exc).__name__})", file=sys.stderr, flush=True)
            return
        with self.lock:
            self.written += samples


class Sink:
    """History records into the machine's scratch store, one JSON line each: a batch takes the store lock once, and
    the file rotates to one previous at `limit` bytes, so a machine's history never grows without bound."""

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
                for record in batch:
                    out.write(json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n")
