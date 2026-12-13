"""One service per runner, one quota poller and decision socket per machine."""
import os
import sys
import threading
import time
from concurrent.futures import Future

from . import polling, process, selection, transport
from .machine import Machine
from .registry import Registry, revision


class Poller:
    """One in-flight probe per instance, shared by scheduled polls and all admissions."""
    def __init__(self, api, machine, stop):
        self.api, self.machine, self.stop = api, machine, stop
        self.lock = threading.Lock()
        self.current = None
        self.flights = {}

    def registry(self):
        with self.lock:
            if self.current is None or self.current.version != revision(self.api):
                self.current = Registry(self.api, allow_empty=True)
            return self.current

    def for_call(self, registry, facts, state, when):
        """Only stale or unverified identities need a second CLI interaction at admission."""
        active = {item["instance"] for item in state["active"].values()}
        problems = {}
        for row in facts:
            name, model = row["name"], row["model"]
            inst = registry.instances.get(name)
            if not inst or name in problems or row["problem"] or not model or inst["host"] != "local":
                continue
            interval = registry.active_poll_seconds if name in active else registry.poll_seconds
            candidate = selection.Candidate(name, model, inst, "", row["provider"])
            record = candidate.current(state)
            identity = row["identity"]
            if (not selection.matches(record, inst) or record.get("handoff_at") != inst["handoff_at"]
                    or ("_account" in identity and record["account"] != identity["_account"])
                    or selection.stale(record, when, interval, inst)):
                problems[name] = self.ensure(registry, name, interval)
        return problems

    def ensure(self, registry, name, interval):
        key = registry.version, name
        with self.lock:
            flight = self.flights.get(key)
            if flight is None:
                flight = self.flights[key] = Future()
                leader = True
            else:
                leader = False
        if not leader:
            return flight.result()
        try:
            try:
                problems = self.poll(registry, name, interval)
            except (Exception, SystemExit) as exc:
                problems = {None: f"limits failed ({type(exc).__name__})"}
            flight.set_result(problems)
            if problems:
                with self.machine.store.lock():
                    for model, detail in problems.items():
                        self.machine.event("poll_failed", instance=name, model=model, reason=detail)
            return problems
        finally:
            with self.lock:
                del self.flights[key]

    def poll(self, registry, name, interval):
        current = registry.context(name)
        current.poll_seconds = interval
        inst = current.instances[name]
        inst.update(_api=self.api, _call={"tools": True})
        pairs = [(name, key) for key, model in current.models.items() if inst["type"] in model["runs_on"]]
        with self.machine.store.lock(shared=True):
            previous = self.machine.read()
        prepared = polling.prepare(current, pairs or [(name, None)], previous)
        with self.machine.store.lock():
            if self.stop.is_set() or revision(self.api) != registry.version:
                return {None: "registry changed during probe"}
            state = self.machine.read()
            prepared.merge(state, selection.now())
            if prepared.updates:
                self.machine.save(state)
        return {c.model: c.problem for c in prepared.choice.candidates.values() if c.problem}

    def maintain(self):
        """Expiry and scheduling remain independent of slow adapter calls."""
        workers, completed = {}, {}
        loaded = None
        while not self.stop.is_set():
            try:
                with self.machine.store.lock():
                    state = self.machine.read()
                    if self.machine.prune(state, selection.now()):
                        self.machine.save(state)
                registry = self.registry()
                if loaded != registry.version:
                    loaded = registry.version
                    completed.clear()
                    workers = {n: pair for n, pair in workers.items() if pair[1].is_alive()}
                active = {item["instance"] for item in state["active"].values()}
                for name, inst in registry.instances.items():
                    if inst["host"] != "local" or getattr(registry.adapters[name], "modelless", False):
                        continue
                    interval = registry.active_poll_seconds if name in active else registry.poll_seconds
                    if name in workers:
                        version, worker = workers[name]
                        if worker.is_alive():
                            continue
                        del workers[name]
                        if version == loaded:
                            completed[name] = time.monotonic()
                    if name in completed and time.monotonic() - completed[name] < interval:
                        continue
                    worker = threading.Thread(target=self.ensure, args=(registry, name, interval), daemon=True)
                    workers[name] = loaded, worker
                    worker.start()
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
            except transport.Unavailable:
                pass  # Only the lock decides takeover.
            time.sleep(1)
