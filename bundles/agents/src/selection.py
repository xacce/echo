"""One selection policy for local calls and the future broker. All times are UTC."""
from datetime import datetime, timezone


def now():
    return datetime.now(timezone.utc)


def timestamp(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("expected an ISO timestamp with time zone")
    return dt.astimezone(timezone.utc)


def stale(limit, when, interval):
    if not limit:
        return True
    reset = limit.get("resets_at")
    if reset:
        return timestamp(reset) <= when
    age = (when - timestamp(limit["checked_at"])).total_seconds()
    return age < 0 or age >= interval


def snapshot(value, when):
    if value is not None and not isinstance(value, dict):
        raise ValueError("limits must be an object or null")
    record = {key: (value or {}).get(key) for key in ("remaining", "resets_at", "source", "account")}
    record["checked_at"] = when.isoformat()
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


def choose(registry, pairs, health, state, owner, session, when):
    """Return the ranked pairs, the audit trail and the earliest known availability."""
    ranked, candidates, times = [], [], []
    for name, key in pairs:
        inst = registry.instances[name]
        limits = state["limits"].get(name, {}) if key is not None else {}
        remaining, reset = limits.get("remaining"), limits.get("resets_at")
        active = [a for a in state["active"].values() if a["instance"] == name]
        reservation = state["reservations"].get(name)
        reasons, waits = [], []
        if health[name]:
            reasons.append("health")
        if (remaining is not None and remaining < inst["handoff_at"]) or (reset and timestamp(reset) > when):
            reasons.append("limit")
            if reset and timestamp(reset) > when:
                waits.append(timestamp(reset))
        if len(active) >= inst["max_parallel"] or (session and any(a["session"] == session for a in active)):
            reasons.append("busy")
        if reservation and (owner["task"] is None or any(reservation.get(k) != v for k, v in owner.items())):
            reasons.append("reserved")
            waits.append(timestamp(reservation["expires_at"]))
        priority = registry.models[key].get("priority", 100) if key else 0
        row = {"instance": name, "model": key, "remaining": remaining, "account": limits.get("account"),
               "model_priority": priority, "priority": inst["priority"], "reasons": reasons}
        if health[name]:
            row["detail"] = health[name]
        if waits:
            row["free_at"] = max(waits).isoformat()
            if "health" not in reasons:
                times.append(max(waits))
        candidates.append(row)
        if not reasons:
            ranked.append((priority, -remaining if remaining is not None else 1, inst["priority"], name, key))
    return [(name, key) for *_, name, key in sorted(ranked)], candidates, min(times).isoformat() if times else None
