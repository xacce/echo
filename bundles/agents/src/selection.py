"""One selection policy for local calls and the future broker. All times are UTC."""
import os
from datetime import datetime, timezone


def now():
    return datetime.now(timezone.utc)


def timestamp(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("expected an ISO timestamp with time zone")
    return dt.astimezone(timezone.utc)


def binding(inst):
    return [inst["type"], os.path.normcase(inst["home"]), inst.get("adapter")]


def matches(record, inst):
    if not record or record.get("binding") != binding(inst):
        return False
    return "_account" not in inst or record.get("account") == inst["_account"]


def stale(limit, when, interval):
    if not limit:
        return True
    age = (when - timestamp(limit["checked_at"])).total_seconds()
    reset = limit.get("resets_at")
    return age < 0 or age >= interval or bool(reset and timestamp(reset) <= when)


def snapshot(value, when, inst):
    if value is not None and not isinstance(value, dict):
        raise ValueError("limits must be an object or null")
    value = value or {}
    record = {key: value.get(key) for key in ("remaining", "resets_at", "source", "account", "windows")}
    if record["account"] is None:
        record["account"] = inst.get("_account")
    record.update(checked_at=when.isoformat(), binding=binding(inst), handoff_at=inst["handoff_at"])
    left = record["remaining"]
    if left is not None and (type(left) not in (int, float) or not 0 <= left <= 1):
        raise ValueError("limits.remaining must be 0..1 or null")
    if record["resets_at"] is not None:
        reset = timestamp(record["resets_at"])
        if reset <= when:
            record.update(remaining=None, resets_at=None)
        else:
            record["resets_at"] = reset.isoformat()
    return record


def effective(record, inst, when):
    """Re-evaluate CLI windows at the current threshold, even between polls."""
    if not matches(record, inst):
        return {}
    if record.get("exhausted"):
        if record.get("resets_at") and timestamp(record["resets_at"]) <= when:
            return {}
        return record
    if record.get("windows"):
        live = [(n, end) for n, end in record["windows"] if not end or end > when.timestamp()]
        blocked = [end for n, end in live if end and (n == 0 or n < inst["handoff_at"])]
        reset = datetime.fromtimestamp(max(blocked), timezone.utc).isoformat() if blocked else None
        return dict(record, remaining=min((n for n, _ in live), default=None), resets_at=reset)
    if record.get("resets_at") and timestamp(record["resets_at"]) <= when:
        return {}
    return record


def merge(previous, update, inst, when, *, poll):
    """A poll refreshes freshness independently of a confirmed block. A parallel exit
    cannot lift exhaustion. Only a new positive poll or the known reset can do so."""
    current = effective(previous, inst, when)
    if not current or current.get("account") != update.get("account"):
        return update
    old_end = current.get("resets_at")
    new_end = update.get("resets_at")
    if update.get("exhausted"):
        if old_end and (not new_end or timestamp(old_end) > timestamp(new_end)):
            update["resets_at"] = old_end
        return update
    blocked = current.get("exhausted") and (not poll or not update.get("remaining"))
    if blocked and new_end and (not old_end or timestamp(new_end) > timestamp(old_end)):
        return dict(current, resets_at=new_end, checked_at=update["checked_at"])
    if blocked or (old_end and (not new_end or timestamp(old_end) > timestamp(new_end))):
        return dict(current, checked_at=update["checked_at"]) if poll else current
    if update["remaining"] is None and not new_end and current.get("windows"):
        return dict(current, checked_at=update["checked_at"])
    return update


def choose(registry, pairs, health, state, owner, session, when):
    """Return the ranked pairs, the audit trail and the earliest known availability."""
    ranked, candidates, times = [], [], []
    for name, key in pairs:
        inst = registry.instances[name]
        limits = effective(state["limits"].get(name), inst, when) if key is not None else {}
        remaining, reset = limits.get("remaining"), limits.get("resets_at")
        active = [a for a in state["active"].values() if a["instance"] == name]
        reservation = state["reservations"].get(name)
        reasons, waits = [], []
        problem = health[name]
        account = limits.get("account")
        adapter = registry.adapters[name]
        if not problem and key and hasattr(adapter, "model_account"):
            account = adapter.model_account(inst, registry.models[key]["runs_on"][inst["type"]])
            if not account:
                problem = "model provider unavailable"
        if problem:
            reasons.append("health")
        low = remaining is not None and (remaining == 0 or remaining < inst["handoff_at"])
        if limits.get("exhausted") or low or reset:
            reasons.append("limit")
            if reset:
                waits.append(timestamp(reset))
        if len(active) >= inst["max_parallel"] or (session and any(a["session"] == session for a in active)):
            reasons.append("busy")
        if reservation and (owner["task"] is None or any(reservation.get(k) != owner[k] for k in ("project", "task"))):
            reasons.append("reserved")
            waits.append(timestamp(reservation["expires_at"]))
        priority = registry.models[key].get("priority", 100) if key else 0
        row = {"instance": name, "model": key, "remaining": remaining, "account": account,
               "model_priority": priority, "priority": inst["priority"], "reasons": reasons}
        if problem:
            row["detail"] = problem
        if waits:
            row["free_at"] = max(waits).isoformat()
            if "health" not in reasons:
                times.append(max(waits))
        candidates.append(row)
        if not reasons:
            ranked.append((priority, -remaining if remaining is not None else 1, inst["priority"], name, key))
    return [(name, key) for *_, name, key in sorted(ranked)], candidates, min(times).isoformat() if times else None
