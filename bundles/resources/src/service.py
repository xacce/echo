"""The machine's collector: one process for every project, runner and slot on the machine, started by a runner.

`resources serve` takes the machine store's `collector` lock: the first to take it serves, the others stand by and
take over when the holder ends (the OS releases the lock with the process). Its runner is its parent, so a runner
that died without stopping its services takes its collector with it; a runner's normal stop closes the pipe it gave
the service (`ECHO_STOP_ON_STDIN`), and POSIX's SIGTERM does the same: either ends it through its clean path — the
history buffered is written and closed, the endpoint removed. The lock decides who serves, never the endpoint file: a
stale one never grants leadership, and a reader told an endpoint whose process is gone knows the collector is not
running.

The collector's settings are the machine's: the unit's defaults and `ECHO_HOME/settings.json`, never the local
`configure` of the project whose runner started it — it serves every project on the machine, and which runner won the
lock must not change how the machine is sampled. A project's local configure for these keys is ignored and the
service says so once, reading the local unit as raw data (a broken local configure cannot stop the service).

The sampling thread polls once for every reader, at `poll_seconds` while someone reads and at `idle_seconds` when
nobody has for `idle_after` seconds, and publishes every sample whole; a reader that returns to an idle collector wakes
it to sample at once. A source that breaks loses only its own values: they stay as the last ones it measured, marked
`stale` with the reason, and the other sources are sampled as usual. A reader gets the last published sample as it
is: it never waits for the next poll, and never for the history write. The writer drains a bounded buffer of samples
into the machine's history store in batches of its own, between a `start` record that opens the collector's epoch and
an `end` record that closes it on a clean stop; a buffer that overflows or a write that fails counts what it lost, and
every sample says how much was lost and how much was written. The history is scratch; the rendezvous store (`runtime`)
is not, so a format change never removes a live collector's lock or endpoint.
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
SLICE_SECONDS = 0.1  # the poller looks at a reader that came back this often while it waits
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


def local_configure(api) -> dict:
    """The project's local `configure` for this unit, read as raw data: the collector ignores it, and reading it
    without the runtime's merging means a broken local configure of these keys can never stop the service."""
    path = api.project.root / "_echo" / "local" / "unit.json"
    try:
        local = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    table = local.get("configure") if isinstance(local, dict) else None
    table = table.get("resources") if isinstance(table, dict) else None
    return table if isinstance(table, dict) else {}


def watch_stdin(stopping: threading.Event) -> None:
    """A runner that starts a service hands it a pipe (`ECHO_STOP_ON_STDIN`): closing it — the runner's normal stop,
    or the runner dying — is the stop request, and it reaches the service on every OS."""
    if sys.stdin is None:
        return

    def watch() -> None:
        try:
            while sys.stdin.buffer.read(1):
                pass
        except (OSError, ValueError, AttributeError):
            pass
        stopping.set()

    threading.Thread(target=watch, name="resources-stop", daemon=True).start()


def serve(api) -> None:
    """Serve this machine or stand by; ends when the runner that started this process ends or asks it to stop."""
    store = api.store("runtime")
    parent = {"pid": os.getppid()}
    if parent["pid"] <= 1:  # POSIX hands an orphan to init: no runner started this process
        return
    parent["birth"] = proc.birth(parent["pid"])
    stopping = threading.Event()
    ignored = sorted(key for key in local_configure(api) if key in DEFAULTS)
    if ignored:
        print(f"resources: the machine's collector ignores the local configure of {', '.join(ignored)}: its settings "
              f"are the machine's ({api.machine / 'settings.json'})", file=sys.stderr, flush=True)
    if os.environ.get("ECHO_STOP_ON_STDIN") == "1":
        watch_stdin(stopping)
    if hasattr(signal, "SIGTERM") and threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, lambda signum, frame: stopping.set())
    while proc.running(parent) and not stopping.is_set():
        try:
            with store.lock(key="collector", wait=0):
                leader(api, parent, stopping)
                return
        except api.Busy:
            pass  # Another runner's collector serves this machine.
        if proc.running(parent) and not stopping.is_set():
            stopping.wait(STANDBY_SECONDS)


def leader(api, parent, stopping=None) -> None:
    """Serve while the parent lives and nobody asks this collector to stop: the sampling thread, the endpoint and the
    history writer of this machine."""
    collector = Collector(api)
    try:
        collector.start()  # the first sample is taken before the endpoint tells anyone about it
        with transport.Server(api.store("runtime"), collector) as server:
            try:
                while proc.running(parent) and not (stopping is not None and stopping.is_set()):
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
        self.known = {}  # name -> the last record a source measured: what a source that breaks keeps as `stale`
        self.started = False
        self.opened = False  # the writer wrote this epoch's `start` record
        self.stopped = False
        self.stopping = threading.Event()
        self.wake = threading.Event()  # a reader came back to an idle collector
        self.poller = None
        self.writer = None

    # The reader's side: a published sample, never a lock held by the poller or the writer -------------------

    def snapshot(self) -> dict:
        """The last published sample as it is: no wait for the next poll or for the history write. A reader that
        comes back after the collector went idle wakes it to sample at once."""
        now = self.clock()
        if now - self.last_read > self.settings["idle_after"]:
            self.wake.set()
        self.last_read = now
        return self.published

    def delay(self) -> float:
        """The poll interval of now: the active one while someone reads, the idle one when nobody has for a while."""
        idle = self.clock() - self.last_read > self.settings["idle_after"]
        return self.settings["idle_seconds"] if idle else self.settings["poll_seconds"]

    # The sample --------------------------------------------------------------------------------------------

    def poll(self) -> dict:
        """Take one sample of every source, publish it and buffer it for the history."""
        if self.stopping.is_set():
            return self.published or {}  # a stopping collector publishes nothing more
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
            if record["quality"] in contract.MEASURED:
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
        """End both threads within one budget, once; what is still buffered goes to the history and the epoch is
        closed, unless a thread is still stuck in the store it writes to."""
        if self.stopped:
            return
        self.stopped = True
        self.stopping.set()
        deadline = time.monotonic() + JOIN_SECONDS
        for thread in (self.poller, self.writer):
            if thread is not None:
                thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if any(thread is not None and thread.is_alive() for thread in (self.poller, self.writer)):
            return  # a thread is still inside the sink: it owns the buffer and the epoch's end
        while batch := self.take():
            self.write(batch)
        if self.opened:
            self.write([self.marker("end")])

    def poll_loop(self) -> None:
        due = self.clock() + self.delay()
        while not self.stopping.is_set():
            if self.wake.is_set():
                self.wake.clear()
                due = min(due, self.clock())  # a reader came back: sample now, not after the idle wait
            left = due - self.clock()
            if left > 0:
                self.stopping.wait(min(left, SLICE_SECONDS))
                continue
            self.safe_poll()
            due = self.clock() + self.delay()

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
        self.opened = self.write([self.marker("start")])
        while not self.stopping.is_set():
            batch = self.take()
            if batch:
                self.write(batch)
            else:
                self.stopping.wait(DRAIN_SECONDS)

    def write(self, batch: list) -> bool:
        """One batch into the history; samples that cannot be written are counted lost, never dropped in silence."""
        samples = sum(1 for record in batch if "seq" in record)
        try:
            self.sink(batch)
        except Exception as exc:  # noqa: BLE001 - a full disk never ends the machine's collector
            with self.lock:
                self.lost += samples
            print(f"resources: history write failed ({type(exc).__name__})", file=sys.stderr, flush=True)
            return False
        with self.lock:
            self.written += samples
        return True


class Sink:
    """History records into the machine's scratch store, one JSON line each: a batch takes the store lock once, and the
    file rotates to one previous as it reaches `limit` bytes, so it never grows past it by more than one record."""

    FILE = "samples.jsonl"
    PREVIOUS = "samples.1.jsonl"

    def __init__(self, store, limit: int):
        self.store, self.limit = store, limit

    def write(self, batch: list) -> None:
        with self.store.lock():
            path, previous = self.store.path / self.FILE, self.store.path / self.PREVIOUS
            out = path.open("a", encoding="utf-8")
            try:
                for record in batch:
                    if out.tell() >= self.limit:
                        out.close()
                        path.replace(previous)
                        out = path.open("a", encoding="utf-8")
                    out.write(json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n")
            finally:
                out.close()
