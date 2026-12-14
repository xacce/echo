"""Account and quota checks shared by the client and the machine service."""
import json
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass

from . import process, selection
from .registry import Registry

# Leave room for the broker to commit and reply before the transport deadline.
PROBE_TIMEOUT = 28


def probe(registry, names, previous, *, quotas):
    health, updates = {}, {}
    for name in names:
        inst, adapter = registry.instances[name], registry.adapters[name]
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


def worker(api, argv):
    """Measure one instance for the broker. Only the parent can publish a snapshot."""
    name, version, interval = argv
    registry = Registry(api)
    if version != registry.version:
        raise api.EchoError("registry changed before probe")
    registry.poll_seconds = int(interval)
    registry.instances[name].update(_api=api, _call={"tools": True})
    pairs = [(name, key) for key in registry.quota_models(name)]
    prepared = prepare(registry, pairs or [(name, None)], json.load(sys.stdin))
    print(json.dumps({"facts": prepared.facts(), "updates": list(prepared.updates.items())}, allow_nan=False))


def isolated(api, registry, name, interval, previous):
    """Bound even non-cooperative adapters, including their child processes."""
    argv = api.command("agents", "probe", [name, registry.version, interval])
    snapshot = {k: {name: previous[k][name]} if name in previous.get(k, {}) else {}
                for k in ("limits", "providers")}
    with tempfile.TemporaryFile() as output:
        proc = process.spawn(argv, api.project.root, output, api.env(), json.dumps(snapshot), supervise=True)
        try:
            code = process.wait(proc, time.monotonic() + PROBE_TIMEOUT)
        except subprocess.TimeoutExpired:
            process.stop(proc)
            raise TimeoutError("quota probe timed out") from None
        if code:
            raise RuntimeError("quota probe failed")
        output.seek(0)
        response = json.load(output)
    choice = selection.Selection(registry, [], {})
    for row in response["facts"]:
        inst = dict(registry.instances[name], **row["identity"])
        choice.candidates[name, row["model"]] = selection.Candidate(
            name, row["model"], inst, row["problem"], row["provider"])
    updates = {tuple(k) if isinstance(k, list) else k: v for k, v in response["updates"]}
    return Prepared(choice, previous, updates)
