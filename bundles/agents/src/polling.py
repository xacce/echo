"""Account and quota checks shared by the client and the machine service."""
import json
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from . import process, selection
from .registry import Registry

# Leave room for the broker to commit and reply before the transport deadline.
PROBE_TIMEOUT = 28


def probe(registry, names, previous, *, quotas):
    health, updates = {}, {}
    for name in names:
        inst, adapter = registry.instances[name], registry.adapters[name]
        if inst.get("_deadline") is not None and time.monotonic() >= inst["_deadline"]:
            raise TimeoutError("call deadline exceeded")
        health[name] = ""
        if inst["host"] != "local":
            health[name] = "remote host unavailable"
            continue
        if not inst["_call"]["tools"] and not getattr(adapter, "supports_no_tools", True):
            health[name] = f"{inst['type']} cannot disable all tools"
            continue
        old = previous.get(name)

        def due(inst=inst, old=old):
            return quotas and selection.due(old, inst, selection.now(), registry.poll_seconds)

        inst["_poll_due"] = due
        stage = "health"
        try:
            if not adapter.health(inst):
                health[name] = inst.get("_health_error", "CLI or account unavailable")
                continue
            if getattr(adapter, "modelless", False) or hasattr(adapter, "model_account"):
                continue
            stage = "limits"
            if due():
                updates[name] = selection.snapshot(adapter.limits(inst), selection.now(), inst)
            record = updates.get(name, old)
            if record:
                inst.setdefault("_account", record["account"])
                if (old and old.get("binding") == selection.binding(inst) and old.get("account") is not None
                        and record["account"] is None):
                    health[name] = "previous account could not be verified"
        except (Exception, SystemExit) as e:
            health[name] = f"{stage} failed ({type(e).__name__})"
    return health, updates


@dataclass
class Prepared:
    choice: selection.Selection
    previous: dict
    updates: dict

    @property
    def registry(self):
        return self.choice.registry

    def facts(self):
        return [c.facts() for c in self.choice.candidates.values()]

    def merge(self, state, when):
        self.choice.merge_polls(state, self.previous, self.updates, when)


def prepare(registry, pairs, previous, session=None):
    """A connected client checks identity only. The store owner supplies the quota snapshot."""
    names = dict.fromkeys(name for name, _ in pairs)
    quotas = previous is not None
    health, updates = probe(registry, names, previous["limits"] if quotas else {}, quotas=quotas)
    choice = selection.Selection(registry, pairs, health, session)
    if quotas:
        choice.poll_providers(previous, updates)
    return Prepared(choice, previous, updates)


def offline(api, registry, pairs, previous, session, *, deadline=None):
    """Keep launch context in the caller. Run arbitrary limits hooks in bounded children.

    Built-in limits read identity and windows collected by their time-limited health checks.
    """
    custom = {name for name, model in pairs if model and "adapter" in registry.instances[name]}
    if not custom:
        return prepare(registry, pairs, previous, session)
    local = [pair for pair in pairs if pair[0] in custom]
    prepared = prepare(registry, [pair for pair in pairs if pair[0] not in custom], previous, session)
    candidates = prepare(registry, local, None, session).choice.candidates
    prepared.choice.candidates.update(candidates)
    due = {}
    for candidate in candidates.values():
        if candidate.problem:
            continue
        old = candidate.current(previous)
        if selection.due(old, candidate.inst, selection.now(), registry.poll_seconds):
            due.setdefault(candidate.name, []).append(candidate)
        else:
            candidate.inst.setdefault("_account", old["account"])
    if not due:
        return prepared
    with ThreadPoolExecutor(max_workers=len(due)) as pool:
        probes = {name: pool.submit(isolated, api, registry, name, registry.poll_seconds, previous,
                                    models=[c.model for c in group], call=registry.instances[name]["_call"],
                                    deadline=deadline)
                  for name, group in due.items()}
        for name, group in due.items():
            try:
                result = probes[name].result()
            except (Exception, SystemExit) as exc:
                for candidate in group:
                    candidate.problem = f"limits failed ({type(exc).__name__})"
                continue
            prepared.updates.update(result.updates)
            for candidate in group:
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
    return prepared


def worker(api, argv):
    """Measure one instance for the broker. Only the parent can publish a snapshot."""
    name, version, interval = argv
    registry = Registry(api)
    if version != registry.version:
        raise api.EchoError("registry changed before probe")
    registry.poll_seconds = int(interval)
    request = json.load(sys.stdin)
    registry.instances[name].update(_api=api, _call=request["call"], _spawn=process.spawn)
    pairs = [(name, key) for key in request["models"]]
    prepared = prepare(registry, pairs or [(name, None)], request["snapshot"])
    unavailable = [c.model for c in prepared.choice.candidates.values() if c.connection_unavailable]
    print(json.dumps({"facts": prepared.facts(), "updates": list(prepared.updates.items()),
                      "unavailable": unavailable}, allow_nan=False))


def isolated(api, registry, name, interval, previous, *, models=None, call=None, deadline=None):
    """Bound even non-cooperative adapters, including their child processes."""
    argv = api.command("agents", "probe", [name, registry.version, interval])
    # Offline callers already selected exactly the stale models. Carry the job
    # only on stdin to a local child, never in the command line or broker RPC.
    snapshot = {k: {name: previous[k][name]} if call is None and name in previous.get(k, {}) else {}
                for k in ("limits", "providers")}
    payload = {"snapshot": snapshot, "call": call or {"tools": True},
               "models": models if models is not None else registry.quota_models(name)}
    timeout = min(PROBE_TIMEOUT, deadline - time.monotonic()) if deadline is not None else PROBE_TIMEOUT
    if timeout <= 0:
        raise TimeoutError("quota probe deadline exceeded")
    with tempfile.TemporaryFile() as output:
        proc = process.spawn(process.guarded(argv, timeout), api.project.root, output, api.env(),
                             json.dumps(payload))
        code = proc.wait()
        if code == process.TIMEOUT_CODE:
            raise TimeoutError("quota probe timed out") from None
        if code:
            raise RuntimeError("quota probe failed")
        output.seek(0)
        response = json.load(output)
    choice = selection.Selection(registry, [], {})
    for row in response["facts"]:
        inst = dict(registry.instances[name], **row["identity"])
        choice.candidates[name, row["model"]] = selection.Candidate(
            name, row["model"], inst, row["problem"], row["provider"],
            connection_unavailable=row["model"] in response["unavailable"])
    updates = {tuple(k) if isinstance(k, list) else k: v for k, v in response["updates"]}
    return Prepared(choice, previous, updates)
