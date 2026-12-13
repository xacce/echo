"""One service per runner, one quota poller and decision socket per machine."""
import json
import os
import sys
import threading
import time
from copy import copy

from . import polling, process, selection, transport
from .machine import Machine
from .registry import Registry, settings


def refresh(api, machine, registry, name, version, stop):
    try:
        poll(api, machine, registry, name, version, stop)
    except (Exception, SystemExit) as exc:
        with machine.store.lock():
            machine.event("poll_failed", instance=name, reason=type(exc).__name__)


def poll(api, machine, registry, name, version, stop):
    """Use a fresh adapter context each round. No credentials or CLI handles in the store."""
    with machine.store.lock(shared=True):
        previous = machine.read()
    inst = dict(registry.instances[name], _api=api, _call={"tools": True})
    current = copy(registry)
    current.instances = {name: inst}
    pairs = [(name, key) for key, model in current.models.items() if inst["type"] in model["runs_on"]]
    health, updates = polling.probe(current, [name], previous["limits"], refresh=True)
    choice = selection.Selection(current, pairs or [(name, None)], health)
    choice.poll_providers(previous, updates, refresh=True)
    with machine.store.lock():
        if stop.is_set() or revision(api) != version:
            return
        state = machine.read()
        choice.merge_polls(state, previous, updates, selection.now())
        if state != previous and updates:
            machine.save(state)
        for candidate in choice.candidates.values():
            if candidate.problem:
                machine.event("poll_failed", instance=name, model=candidate.model, reason=candidate.problem)


def revision(api):
    try:
        return (api.machine / "settings.json").stat().st_mtime_ns
    except FileNotFoundError:
        return None


def maintain(api, machine, stop):
    """Prune leases independently of slow CLIs. At most one poll per instance at a time."""
    registry = None
    loaded = None
    initial = True
    workers, attempted = {}, {}
    while not stop.is_set():
        try:
            with machine.store.lock():
                state = machine.read()
                if machine.prune(state, selection.now()):
                    machine.save(state)
            version = revision(api)
            if registry is None or loaded != version:
                if initial:
                    initial = False
                    config = settings(api, allow_empty=True)
                else:
                    # api.settings is cached for the lifetime of a command.
                    result = api.run("agents", "registry", capture_output=True, timeout=10, check=True)
                    config = json.loads(result.stdout)
                registry = Registry(api, config=config)
                loaded = version
                attempted.clear()
                workers = {name: worker for name, worker in workers.items() if worker.is_alive()}
            active = {item["instance"] for item in state["active"].values()}
            for name, inst in registry.instances.items():
                if inst["host"] != "local" or getattr(registry.adapters[name], "modelless", False):
                    continue
                interval = registry.active_poll_seconds if name in active else registry.poll_seconds
                if name in workers and workers[name].is_alive():
                    continue
                if name in attempted and time.monotonic() - attempted[name] < interval:
                    continue
                attempted[name] = time.monotonic()
                workers[name] = threading.Thread(target=refresh, daemon=True,
                                                 args=(api, machine, registry, name, version, stop))
                workers[name].start()
        except (Exception, SystemExit) as exc:
            print(f"broker maintenance failed ({type(exc).__name__})", file=sys.stderr, flush=True)
            stop.wait(5)
            continue
        stop.wait(.5)


def leader(api, machine, parent):
    with transport.Server(machine, os.getpid()) as server:
        stop = threading.Event()
        worker = threading.Thread(target=maintain, args=(api, machine, stop), daemon=True)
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
