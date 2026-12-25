"""Account and quota checks shared by the client and the machine service."""
import json
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, wait
from dataclasses import dataclass
from functools import partial

from . import adapters, process, selection
from .registry import Registry

# One child checks one instance: a health check of two slow CLI commands (adapters.common.CLI_SECONDS) and its start.
PROBE_TIMEOUT = 65
# How long a choice waits for a slow check while another instance is ready to take the call. Instances which
# answer within it are ranked by priority.
PATIENCE_SECONDS = 20


def patiently(flights, ready, timeout=None, deadline=None):
    """Wait for {key: Future}. After a while, ready({key: finished Future}) may end the wait early.

    The while is PATIENCE_SECONDS, and at most half of what is left until the timeout or the caller's deadline:
    a choice made as the time runs out leaves nothing for the call itself.
    """
    start = time.monotonic()
    end = None if timeout is None else start + timeout
    limits = [at for at in (end, deadline) if at is not None]
    patient = start + min([PATIENCE_SECONDS, *(max(0, at - start) / 2 for at in limits)])
    while True:
        done = {key: flight for key, flight in flights.items() if flight.done()}
        when = time.monotonic()
        if (len(done) == len(flights) or (end is not None and when >= end)
                or (ready and when >= patient and ready(done))):
            return done
        wake = [at - when for at in (end, patient if ready and when < patient else None) if at is not None]
        wait([flight for key, flight in flights.items() if key not in done], timeout=min(wake, default=None),
             return_when=FIRST_COMPLETED)


def gather(tasks, ready=None, deadline=None):
    """Run {key: task(cancel)} at once. A task given up on is cancelled and left out of {key: result}."""
    if len(tasks) < 2:
        return {key: task(threading.Event()) for key, task in tasks.items()}

    def run(task, cancel, flight):
        try:
            flight.set_result(task(cancel))
        except BaseException as exc:
            flight.set_exception(exc)

    flights, running = {}, {}
    for key, task in tasks.items():
        flights[key], cancel = Future(), threading.Event()
        # A daemon: an adapter which ignores the cancellation must not keep the caller's process alive.
        thread = threading.Thread(target=run, args=(task, cancel, flights[key]), daemon=True)
        running[key] = cancel, thread
        thread.start()
    try:
        done = patiently(flights, ready and (lambda done: ready({k: f.result() for k, f in done.items()})),
                         deadline=deadline)
        return {key: done[key].result() for key in tasks if key in done}
    finally:
        left = [running[key] for key, flight in flights.items() if not flight.done()]
        for cancel, _ in left:
            cancel.set()
        for _, thread in left:
            thread.join(1)


def check(registry, name, models, old, *, quotas):
    """One instance's health, account and due quota, as (problem, {name: quota snapshot})."""
    inst, adapter = registry.instances[name], registry.adapters[name]
    updates = {}
    if inst["host"] != "local":
        return "remote host unavailable", updates

    def due(inst=inst, old=old):
        return quotas and selection.due(old, inst, selection.now(), registry.poll_seconds)

    inst["_poll_due"] = due
    stage = "health"
    try:
        if not adapter.health(inst):
            return inst.get("_health_error", "CLI or account unavailable"), updates
        if hasattr(adapter, "model_account"):
            # This may list the CLI's models: do it here, beside the other instances, and report its failure.
            for key in models:
                if key:
                    adapter.model_account(inst, registry.models[key]["runs_on"][inst["type"]])
            return "", updates
        if getattr(adapter, "modelless", False):
            return "", updates
        stage = "limits"
        if due():
            updates[name] = selection.snapshot(adapter.limits(inst), selection.now(), inst)
        record = updates.get(name, old)
        if record:
            inst.setdefault("_account", record["account"])
            if (old and old.get("binding") == selection.binding(inst) and old.get("account") is not None
                    and record["account"] is None):
                return "previous account could not be verified", updates
    except (Exception, SystemExit) as e:
        return f"{stage} failed ({type(e).__name__})", updates
    return "", updates


@dataclass
class Prepared:
    choice: selection.Selection
    previous: dict
    updates: dict
    binding_error: str | None = None
    skipped: bool = False  # a slow check was not waited for

    @property
    def registry(self):
        return self.choice.registry

    def facts(self):
        return [c.facts() for c in self.choice.candidates.values()]

    def merge(self, state, when):
        self.choice.merge_polls(state, self.previous, self.updates, when)


def local(registry, name, models, previous, session, cancel, *, quotas):
    """Check one instance in this process."""
    inst = registry.instances[name]
    if inst.get("_deadline") is not None and time.monotonic() >= inst["_deadline"]:
        raise TimeoutError("call deadline exceeded")
    inst["_cancel"] = cancel
    try:
        problem, updates = check(registry, name, models, previous["limits"].get(name) if quotas else None,
                                 quotas=quotas)
    finally:
        del inst["_cancel"]
    choice = selection.Selection(registry, [(name, model) for model in models], {name: problem}, session)
    if quotas:
        choice.poll_providers(previous, updates)
    return Prepared(choice, previous, updates)


def failed(registry, name, models, problem):
    choice = selection.Selection(registry, [], {})
    for model in models:
        choice.candidates[name, model] = selection.Candidate(name, model, registry.instances[name], problem)
    return choice


def by_name(pairs):
    groups = {}
    for name, model in pairs:
        groups.setdefault(name, []).append(model)
    return groups


def assemble(registry, pairs, previous, tasks, fits, deadline=None):
    """Check the instances at once, without waiting for a slow one while fits(candidates) accepts a checked one."""
    parts = gather(tasks, fits and (lambda done: fits([c for p in done.values() for c in p.choice.candidates.values()])),
                   deadline)
    prepared = Prepared(selection.Selection(registry, [], {}), previous, {})
    for name, part in parts.items():
        prepared.updates.update(part.updates)
        prepared.binding_error = part.binding_error or prepared.binding_error
    for name, model in pairs:
        if name not in parts:
            prepared.skipped = True
            candidate = selection.Candidate(name, model, registry.instances[name], "health check still running")
        else:
            candidate = parts[name].choice.candidates.get((name, model))
        if candidate:
            prepared.choice.candidates[name, model] = candidate
    return prepared


def prepare(registry, pairs, previous, session=None, *, fits=None):
    """A connected client checks identity only. The store owner supplies the quota snapshot."""
    quotas = previous is not None
    tasks = {name: partial(local, registry, name, models, previous, session, quotas=quotas)
             for name, models in by_name(pairs).items()}
    return assemble(registry, pairs, previous, tasks, fits)


def bounded(api, registry, pairs, previous, session, deadline, *, fits=None):
    """Run custom health, account and any due quota check in a single guarded process."""
    def child(name, models, cancel):
        try:
            return isolated(api, registry, name, registry.poll_seconds, previous, models=models,
                            call=registry.instances[name]["_call"], deadline=deadline, session=session,
                            identity_only=previous is None, reuse=True, cancel=cancel)
        except (Exception, SystemExit) as exc:
            choice = failed(registry, name, models, f"health failed ({type(exc).__name__})")
            return Prepared(choice, previous, {})

    tasks = {}
    for name, models in by_name(pairs).items():
        inst = registry.instances[name]
        tasks[name] = (partial(child, name, models) if inst["host"] == "local" and "adapter" in inst else
                       partial(local, registry, name, models, previous, session, quotas=previous is not None))
    return assemble(registry, pairs, previous, tasks, fits, deadline)


def offline(api, registry, pairs, previous, session, *, deadline=None, fits=None):
    """Keep launch context in the caller. Run arbitrary limits hooks in bounded children.

    Built-in limits read identity and windows collected by their time-limited health checks.
    """
    custom = {name for name, model in pairs if model and "adapter" in registry.instances[name]}

    def measured(name, models, cancel):
        part = local(registry, name, models, None, session, cancel, quotas=False)
        part.previous = previous
        due = []
        for candidate in part.choice.candidates.values():
            if candidate.problem:
                continue
            old = candidate.current(previous)
            if selection.due(old, candidate.inst, selection.now(), registry.poll_seconds):
                due.append(candidate)
            else:
                candidate.inst.setdefault("_account", old["account"])
        if not due:
            return part
        try:
            result = isolated(api, registry, name, registry.poll_seconds, previous, models=[c.model for c in due],
                              call=registry.instances[name]["_call"], deadline=deadline, cancel=cancel)
        except (Exception, SystemExit) as exc:
            for candidate in due:
                candidate.problem = f"limits failed ({type(exc).__name__})"
            return part
        part.updates.update(result.updates)
        for candidate in due:
            checked = result.choice.candidates[name, candidate.model]
            candidate.problem = checked.problem
            account = checked.inst.get("_account")
            old = candidate.current(previous)
            if not candidate.problem:
                if candidate.provider != checked.provider or candidate.inst.get("_account", account) != account:
                    candidate.problem = "account changed while polling"
                elif (old and old.get("binding") == selection.binding(candidate.inst)
                      and old.get("account") is not None and account is None):
                    candidate.problem = "previous account could not be verified"
                else:
                    candidate.inst["_account"] = account
        return part

    tasks = {name: partial(measured, name, models) if name in custom else
             partial(local, registry, name, models, previous, session, quotas=True)
             for name, models in by_name(pairs).items()}
    return assemble(registry, pairs, previous, tasks, fits, deadline)


def worker(api, argv):
    """Measure one instance for the broker. Only the parent can publish a snapshot."""
    name, version, interval = argv
    registry = Registry(api)
    if version != registry.version:
        raise api.EchoError("registry changed before probe")
    registry.poll_seconds = int(interval)
    request = json.load(sys.stdin)
    inst = registry.instances[name]
    if request.get("verify_handler"):
        handler = adapters.session_binding(registry.adapters[name], inst)
        if request.get("session") and handler != request["session"].get("handler"):
            print(json.dumps({"binding_error": "session handler changed or cannot be verified"}))
            return
        inst["_handler"] = handler
    inst.update(_api=api, _call=request["call"], _spawn=partial(process.spawn, contained=True))
    pairs = [(name, key) for key in request["models"]]
    prepared = prepare(registry, pairs or [(name, None)], request["snapshot"], request.get("session"))
    unavailable = [c.model for c in prepared.choice.candidates.values() if c.connection_unavailable]
    print(json.dumps({"facts": prepared.facts(), "updates": list(prepared.updates.items()),
                      "unavailable": unavailable}, allow_nan=False))


def isolated(api, registry, name, interval, previous, *, models=None, call=None, deadline=None,
             session=None, identity_only=False, reuse=False, cancel=None):
    """Bound even non-cooperative adapters, including their child processes."""
    if reuse and previous is not None:
        # A child clock reading must not undo the caller's decision that a
        # cached quota already expired, even across a backwards adjustment.
        records = previous.get("providers", {}).get(name, {}).values()
        if not records:
            records = [previous["limits"].get(name)]
        when = selection.now()
        if any(selection.due(old, registry.instances[name], when, interval) for old in records):
            interval = 0
    argv = api.command("agents", "probe", [name, registry.version, interval])
    # Offline callers already selected exactly the stale models. Carry the job
    # only on stdin to a local child, never in the command line or broker RPC.
    snapshot = {k: {name: previous[k][name]} if (call is None or reuse) and name in (previous or {}).get(k, {}) else {}
                for k in ("limits", "providers")}
    payload = {"snapshot": None if identity_only else snapshot, "call": call or {"tools": True},
               "session": session, "verify_handler": reuse,
               "models": models if models is not None else registry.quota_models(name)}
    response = process.guarded_json(api, argv, payload, PROBE_TIMEOUT, deadline, cancel)
    choice = selection.Selection(registry, [], {})
    if "binding_error" in response:
        return Prepared(choice, previous, {}, response["binding_error"])
    for row in response["facts"]:
        inst = dict(registry.instances[name], **row["identity"])
        choice.candidates[name, row["model"]] = selection.Candidate(
            name, row["model"], inst, row["problem"], row["provider"],
            connection_unavailable=row["model"] in response["unavailable"],
            session_account_changed=row.get("session_account_changed", False))
    updates = {tuple(k) if isinstance(k, list) else k: v for k, v in response["updates"]}
    return Prepared(choice, previous, updates)
