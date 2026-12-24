"""One service per runner, one quota poller and decision socket per machine."""
import os
import sys
import threading
import time
from concurrent.futures import Future

from . import polling, process, selection, transport
from .machine import Machine
from .registry import Registry, revision

# A decision answers within this, below the transport's reply deadline. A poll which takes longer goes on and
# publishes its observation for the next one.
WAIT_SECONDS = 30


def intervals(registry, state):
    active = {item["instance"] for item in state["active"].values()}
    return {name: registry.active_poll_seconds if name in active else registry.poll_seconds
            for name in registry.instances}


class Poller:
    """One in-flight probe per instance, shared by scheduled polls and all admissions."""
    def __init__(self, api, machine, stop):
        self.api, self.machine, self.stop = api, machine, stop
        self.lock = threading.Lock()
        self.current = None
        self.flights = {}
        self.rechecks = {}
        self.failures = {}
        self.providers = {}

    def registry(self):
        with self.lock:
            if self.current is None or self.current.version != revision(self.api):
                self.current = Registry(self.api, allow_empty=True)
                self.failures.clear()
                self.providers.clear()
            return self.current

    def for_call(self, registry, facts, state, when, reservation=None, deadline=None, resume=None,
                 ready=None):
        """Only stale or unverified identities need a second CLI interaction at admission."""
        periods = intervals(registry, state)
        for name, grant in state["reservations"].items():
            if reservation and grant.get("token") == reservation:
                periods[name] = 0
        pending = {}
        for row in facts:
            name, model = row["name"], row["model"]
            inst = registry.instances.get(name)
            if not inst or name in pending or row["problem"] or not model or inst["host"] != "local":
                continue
            record = selection.Candidate(name, model, inst, "", row["provider"]).current(state)
            identity = row["identity"]
            if resume and record and record.get("account") is not None and "_account" not in identity:
                periods[name] = 0  # A limits-only adapter has no independent login check.
            if record and "_account" in identity and record["account"] != identity["_account"]:
                periods[name] = 0
            if selection.due(record, inst, when, periods[name]):
                pending[name] = self.schedule(registry, name, periods[name])
        timeout = min(polling.PROBE_TIMEOUT + 2, WAIT_SECONDS)
        if deadline is not None:
            timeout = min(timeout, max(0, deadline - time.monotonic()))

        def problems(done):
            return {name: done[name].result() if name in done else {None: "quota probe timed out"}
                    for name in pending}

        enough = ready and (lambda done: ready(problems(done)))
        return problems(polling.patiently(pending, enough, timeout))

    def schedule(self, registry, name, interval):
        key = registry.version, name
        with self.lock:
            if key in self.flights:
                if interval:
                    return self.flights[key]
                # Resume and reservation checks require an observation made
                # after the request. Share the next probe, never the older one.
                return self.rechecks.setdefault(key, Future())
            flight = Future()
            failed = self.failures.get(key)
            if interval and failed and time.monotonic() < failed[0]:
                flight.set_result(failed[1])
                return flight
            self.start(registry, name, interval, flight)
            return flight

    def start(self, registry, name, interval, flight):
        """Called under the scheduler lock, after any previous probe has published."""
        self.flights[registry.version, name] = flight
        threading.Thread(target=self.measure, args=(registry, name, interval, flight), daemon=True).start()

    def measure(self, registry, name, interval, flight):
        key = registry.version, name
        try:
            problems = self.poll(registry, name, interval)
        except (Exception, SystemExit) as exc:
            problems = {None: f"limits failed ({type(exc).__name__})"}
        with self.lock:
            if problems:
                self.failures[key] = time.monotonic() + min(5, interval), problems
            else:
                self.failures.pop(key, None)
            del self.flights[key]
            recheck = self.rechecks.pop(key, None)
            if recheck is not None:
                self.start(registry, name, 0, recheck)
            flight.set_result(problems)
        if problems:
            with self.machine.store.lock():
                for model, detail in problems.items():
                    self.machine.event("poll_failed", instance=name, model=model, reason=detail)

    def poll(self, registry, name, interval):
        previous = self.machine.snapshot()
        prepared = polling.isolated(self.api, registry, name, interval, previous)
        with self.machine.store.lock():
            if self.stop.is_set() or revision(self.api) != registry.version:
                return {None: "registry changed during probe"}
            state = self.machine.load()
            prepared.merge(state, selection.now())
            if prepared.updates:
                self.machine.save(state)
        candidates = prepared.choice.candidates.values()
        # A missing model connection is a normal inventory observation. Only
        # failed measurements need the short retry cycle.
        missing_at = selection.now() if any(c.connection_unavailable for c in candidates) else None
        with self.lock:
            self.providers[registry.version, name] = ({c.provider for c in candidates if not c.problem}, missing_at)
        return {c.model: c.problem for c in candidates if c.problem and not c.connection_unavailable}

    def schedule_due(self, registry, state, when):
        """Use actual observations across elections, even if a probe reused a fresh record."""
        for name, interval in intervals(registry, state).items():
            inst = registry.instances[name]
            adapter = registry.adapters[name]
            if (inst["host"] != "local" or getattr(adapter, "modelless", False)
                    or registry.quota_problem(name)):
                continue
            if hasattr(adapter, "model_account"):
                with self.lock:
                    key = registry.version, name
                    providers, missing_at = self.providers.get(key, (None, None))
                    if key in self.failures or (missing_at and (when - missing_at).total_seconds() >= interval):
                        providers = None
            else:
                providers = {None}
            if providers is None or any(selection.due(selection.Candidate(name, None, inst, "", p).current(state),
                                                      inst, when, interval) for p in providers):
                self.schedule(registry, name, interval)

    def maintain(self):
        """Expiry and scheduling remain independent of slow adapter calls."""
        while not self.stop.is_set():
            try:
                with self.machine.store.lock():
                    state = self.machine.load()
                    when = selection.now()
                    if self.machine.prune(state, when):
                        self.machine.save(state)
                self.schedule_due(self.registry(), state, when)
            except (Exception, SystemExit) as exc:
                print(f"broker maintenance failed ({type(exc).__name__})", file=sys.stderr, flush=True)
                self.stop.wait(5)
                continue
            self.stop.wait(.5)


def leader(api, machine, parent):
    with transport.Server(machine, os.getpid()) as server:
        stop = threading.Event()
        machine.poller = Poller(api, machine, stop)
        worker = threading.Thread(target=machine.poller.maintain, daemon=True)
        worker.start()
        try:
            while process.running(parent):
                server.handle_request()
        finally:
            stop.set()
            (machine.store.path / transport.ENDPOINT).unlink(missing_ok=True)


def serve(api):
    """The OS releases the election lock on death. A stale endpoint never grants leadership."""
    machine = Machine(api)
    pid = os.getppid()
    parent = {"pid": pid, "birth": process.birth(pid)}
    while process.running(parent):
        try:
            with machine.store.lock(key="broker", wait=0):
                leader(api, machine, parent)
                return
        except api.Busy:
            try:
                transport.exchange(machine.store.path, {"op": "ping"})
            except (transport.Unavailable, transport.Incompatible):
                pass  # Only the lock decides takeover.
            time.sleep(1)
