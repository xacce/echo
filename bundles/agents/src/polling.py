"""Account and quota checks shared by the client and the machine service."""
from dataclasses import dataclass

from . import selection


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
            return quotas and (not selection.matches(old, inst) or old.get("handoff_at") != inst["handoff_at"]
                               or selection.stale(old, selection.now(), registry.poll_seconds, inst))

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
