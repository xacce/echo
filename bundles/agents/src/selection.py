"""One selection policy for clients and the machine broker. All times are UTC."""
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


def now():
    return datetime.now(timezone.utc)


def timestamp(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("expected an ISO timestamp with time zone")
    return dt.astimezone(timezone.utc)


def reservation_expired(grant, when):
    """Bound a local grant across leader changes, clock corrections and machine restarts."""
    end = timestamp(grant["expires_at"])
    if when >= end:
        return True
    if "issued_at" not in grant:
        return False  # Existing grants only carry their UTC deadline.
    start = timestamp(grant["issued_at"])
    elapsed = time.monotonic() - grant["issued_monotonic"]
    return when < start or not 0 <= elapsed < (end - start).total_seconds()


def binding(inst):
    return [inst["type"], os.path.normcase(inst["home"]), inst.get("adapter")]


def matches(record, inst):
    if not record or record.get("binding") != binding(inst):
        return False
    return "_account" not in inst or record.get("account") == inst["_account"]


def low(remaining, threshold):
    return remaining is not None and (remaining == 0 or remaining < threshold)


def windows_for(inst, windows, when):
    active = [(max(0, left), end) for left, end in windows if not end or end > when.timestamp()]
    blocked = [end for left, end in active if end and low(left, inst["handoff_at"])]
    return {"remaining": min((left for left, _ in active), default=None), "windows": active,
            "resets_at": datetime.fromtimestamp(max(blocked), timezone.utc).isoformat() if blocked else None}


def stale(limit, when, interval, inst=None):
    if not limit:
        return True
    age = (when - timestamp(limit["checked_at"])).total_seconds()
    if age < 0 or age >= interval:
        return True
    if inst and limit.get("windows") and not limit.get("exhausted"):
        # Check the window that constrained this threshold at the previous observation.
        limit = windows_for(inst, limit["windows"], timestamp(limit["checked_at"]))
    reset = limit.get("resets_at")
    return bool(reset and timestamp(reset) <= when)


def retry_time(when, seconds):
    return (when + timedelta(seconds=seconds)).isoformat()


def due(record, inst, when, interval):
    return (not matches(record, inst) or record.get("handoff_at") != inst["handoff_at"]
            or stale(record, when, interval, inst))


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
        return dict(record, **windows_for(inst, record["windows"], when))
    if record.get("resets_at") and timestamp(record["resets_at"]) <= when:
        return {}
    return record


def merge(previous, update, inst, when, *, poll):
    """A poll refreshes freshness independently of a confirmed block. A parallel exit
    cannot lift exhaustion. Only a new positive poll or the known reset can do so."""
    current = effective(previous, inst, when)
    if (previous and previous.get("binding") == binding(inst) and previous.get("account") is not None
            and update.get("account") is None):
        return previous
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


def schedule_trial(record, inst, when, seconds):
    """An empty background poll cannot refresh a quota reported only on the CLI stream."""
    live = effective(record, inst, when)
    if live.get("exhausted") or (live.get("windows") and low(live["remaining"], inst["handoff_at"])):
        if not live.get("resets_at") and not live.get("retry_at"):
            return dict(record, retry_at=retry_time(when, seconds))
    return record


def after_exit(current, update, inst, when, kind, success, trial, retry_seconds):
    """Only the admitted trial may clear its block without a positive quota poll."""
    live = effective(current, inst, when)
    if trial and live.get("retry_at") == trial and not live.get("resets_at"):
        if success:
            return schedule_trial(update, inst, when, retry_seconds)
        if kind != "limit":
            return dict(current, retry_at=retry_time(when, retry_seconds))
    if kind == "limit":
        update["exhausted"] = True
    record = merge(current, update, inst, when, poll=False)
    return schedule_trial(record, inst, when, retry_seconds)


@dataclass
class Candidate:
    name: str
    model: str | None
    inst: dict
    problem: str
    provider: str | None = None
    model_priority: int = 0
    connection_unavailable: bool = False
    session_account_changed: bool = False

    def check_session_account(self, session):
        if not session or self.problem or "_account" not in self.inst:
            return
        previous, current = session.get("account"), self.inst["_account"]
        if previous != current:
            self.problem = "session account changed or unavailable"
            if isinstance(previous, dict) or isinstance(current, dict):
                # Another model's provider can be available while the session's provider is offline.
                self.session_account_changed = bool(
                    isinstance(previous, dict) and isinstance(current, dict)
                    and previous.get("provider") == current.get("provider")
                    and previous.get("id") and current.get("id") and previous["id"] != current["id"])
            else:
                self.session_account_changed = bool(previous and current)

    def facts(self):
        """Only client observations travel over the socket. Policy comes from the registry."""
        return {"name": self.name, "model": self.model, "provider": self.provider, "problem": self.problem,
                "session_account_changed": self.session_account_changed,
                "identity": {k: self.inst[k] for k in ("_account", "_handler") if k in self.inst}}

    def policy(self):
        """Freeze enough of the decision to account for a late exit after settings change."""
        keys = ("type", "home", "host", "adapter", "_account", "_handler", "priority", "handoff_at", "max_parallel")
        policy = vars(self).copy()
        policy.pop("session_account_changed")  # Admission only, not part of the stored exit policy.
        return {**policy, "inst": {k: self.inst[k] for k in keys if k in self.inst}}

    def reservation(self, filters):
        return {"instance": self.name, "model": self.model, "provider": self.provider,
                "account": self.inst.get("_account"), "host": self.inst["host"],
                "binding": binding(self.inst), "model_binding": self.inst.get("_model"),
                "handler": self.inst.get("_handler"), "filters": filters}

    def claims(self, item, info, token, filters):
        return (bool(token) and item.get("token") == token and owns(item, info)
                and all(k in item and item[k] == v for k, v in self.reservation(filters).items()))

    def current(self, state):
        """The last confirmed login is the snapshot shown by status."""
        if self.provider is None:
            return state["limits"].get(self.name)
        return state.get("providers", {}).get(self.name, {}).get(self.provider)

    def account_key(self, binding, account):
        return json.dumps([self.name, self.provider, binding, account], sort_keys=True)

    def read(self, state):
        current = self.current(state)
        if matches(current, self.inst):
            return current
        key = self.account_key(binding(self.inst), self.inst.get("_account"))
        return state.get("accounts", {}).get(key)

    def activate(self, state, record):
        """Move the displaced account aside. A return or late exit can still find its quota."""
        current = self.current(state)
        if current and current.get("binding") and not matches(current, self.inst):
            accounts = state.setdefault("accounts", {})
            accounts[self.account_key(current["binding"], current.get("account"))] = current
            accounts.pop(self.account_key(record["binding"], record["account"]), None)
        if self.provider is None:
            state["limits"][self.name] = record
        else:
            state.setdefault("providers", {}).setdefault(self.name, {})[self.provider] = record

    def write_exit(self, state, record):
        if matches(self.current(state), self.inst):
            self.activate(state, record)
        else:
            key = self.account_key(record["binding"], record["account"])
            state["accounts"][key] = record


class Selection:
    """One filtered set, including the account for each binding. Reuse it at exit."""
    def __init__(self, registry, pairs, health, session=None):
        self.registry = registry
        self.candidates = {}
        for name, key in pairs:
            inst = registry.instances[name]
            adapter = registry.adapters[name]
            problem = health[name]
            provider = None
            unavailable = False
            if not problem and key and hasattr(adapter, "model_account"):
                account, problem = adapter.model_account(inst, registry.models[key]["runs_on"][inst["type"]])
                unavailable = bool(problem)
                if account:
                    provider = account["provider"]
                    inst = dict(inst, _account=account)
                    if session and not account.get("id"):
                        problem = "cannot verify the session's provider connection"
            # the rank needs the call's model_tag: the broker sets it from the registry (machine.candidates)
            candidate = Candidate(name, key, inst, problem, provider, connection_unavailable=unavailable)
            candidate.check_session_account(session)
            self.candidates[name, key] = candidate

    def poll_providers(self, previous, updates):
        """Resolve per-model quota outside the store lock, once per provider."""
        failures = {}
        for candidate in self.candidates.values():
            if not candidate.provider or candidate.problem:
                continue
            key = candidate.name, candidate.provider
            if key in failures:
                candidate.problem = failures[key]
                continue
            current = candidate.current(previous)
            inst = candidate.inst
            if key not in updates and due(current, inst, now(), self.registry.poll_seconds):
                try:
                    value = self.registry.adapters[candidate.name].limits(inst)
                    updates[key] = snapshot(value, now(), inst)
                except (Exception, SystemExit) as exc:
                    failures[key] = candidate.problem = f"limits failed ({type(exc).__name__})"

    def merge_polls(self, state, previous, updates, when):
        """Validate snapshots against the locked state. Never run adapter code here."""
        for candidate in self.candidates.values():
            if candidate.problem or getattr(self.registry.adapters[candidate.name], "modelless", False):
                continue
            inst = candidate.inst
            current = candidate.current(state)
            if (candidate.provider and current and current.get("binding") == binding(inst)
                    and (current.get("account") or {}).get("id") and not inst["_account"].get("id")):
                candidate.problem = "previous provider connection could not be verified"
                continue
            record = candidate.read(state)
            if current != candidate.current(previous):
                if not matches(current, inst):
                    candidate.problem = "account changed while polling"
                continue
            key = (candidate.name, candidate.provider) if candidate.provider else candidate.name
            update = updates.get(key)
            if record:
                # Arm old snapshots before a null poll advances checked_at.
                record = schedule_trial(record, inst, timestamp(record["checked_at"]), self.registry.retry_seconds)
            if update and candidate.read(previous) == candidate.read(state):
                record = merge(record, update, inst, when, poll=True)
            if not matches(record, inst):
                candidate.problem = "account changed before launch"
                continue
            candidate.activate(state, schedule_trial(record, inst, when, self.registry.retry_seconds))


def filters(job):
    return {"agent_tags": sorted(set(job.get("agent_tags", []))), "model_tag": job.get("model_tag"),
            "tools": job.get("tools", True)}


def owns(reservation, info):
    if any(reservation.get(k) != info.get(k) for k in ("project", "task", "unit")):
        return False
    if reservation.get("session"):
        return reservation["session"] == info["session"]
    return info["task"] is not None


def _clock(when):
    return when.astimezone(timezone.utc).strftime("%H:%M")


def _iso(at):
    if at is None:
        return None
    if isinstance(at, str):
        try:
            return timestamp(at).isoformat()
        except (TypeError, ValueError):
            return at
    return at.isoformat()


def reason_entries(facts):
    """Structured short reasons from choose facts, for combining and formatting in one place."""
    entries = []
    for fact in facts:
        name, reasons = fact["name"], fact["reasons"]
        if "health" in reasons:
            entries.append({"instance": name, "reason": "health"})
        if "limit" in reasons:
            entries.append({"instance": name, "reason": "limit", "until": _iso(fact.get("limit_at"))})
        if "busy" in reasons and fact.get("busy"):
            entry = {"instance": name, "reason": "busy", "text": fact["busy"]}
            if reasons == ["busy"]:
                entry["only"] = True
            entries.append(entry)
        if "reserved" in reasons:
            entries.append({"instance": name, "reason": "reserved", "until": _iso(fact.get("reserved_at"))})
    return entries


def any_moment(entries):
    """A candidate held back by nothing but running calls may be free any moment: no quota date of another one may
    put the call to sleep past that."""
    return any(entry.get("only") for entry in entries)


def format_reasons(entries):
    """Format combined per-instance reasons once: named reasons, deduplicated per instance, quota times kept."""
    entries = [entry for entry in entries or [] if isinstance(entry, dict)]
    if not entries:
        return ""
    names = list(dict.fromkeys(entry.get("instance") for entry in entries
                               if isinstance(entry.get("instance"), str)))
    many = len(names) > 1
    health, busy = [], []
    limits, reserved, network = {}, {}, {}
    for entry in entries:
        name, reason = entry.get("instance"), entry.get("reason")
        if not isinstance(name, str) or not name:
            continue
        if reason == "health":
            if name not in health:
                health.append(name)
        elif reason == "limit":
            at = _iso(entry.get("until"))
            limits.setdefault(name, {})[at] = at
        elif reason == "busy":
            text = entry.get("text") or (f"{name} {entry.get('detail')}" if entry.get("detail") else name)
            if text not in busy:
                busy.append(text)
        elif reason == "reserved":
            at = _iso(entry.get("until"))
            reserved.setdefault(name, {})[at] = at
        elif reason == "network":
            at = _iso(entry.get("until"))
            network.setdefault(name, {})[at] = at

    def times_text(values):
        out = []
        for at in values.values():
            clock = "unknown"
            if at:
                try:
                    clock = _clock(timestamp(at))
                except (TypeError, ValueError, AttributeError):
                    clock = str(at)
            if clock not in out:
                out.append(clock)
        return out

    def named_entries(group):
        out = []
        for name, values in group.items():
            clocks = times_text(values)
            if not clocks:
                out.append(name)
            elif len(clocks) == 1:
                out.append(f"{name} until {clocks[0]}" if clocks[0] != "unknown" else name)
            else:
                out.append(f"{name} until " + ", ".join(clocks))
        return out

    parts = []
    if health:
        parts.append("health: " + ", ".join(health))
    if limits:
        if not many:
            clocks = times_text(next(iter(limits.values())))
            parts.append("limit until " + ", ".join(clocks) if clocks and clocks != ["unknown"] else "limit")
        else:
            parts.append("limit: " + ", ".join(named_entries(limits)))
    if busy:
        parts.append("busy: " + ", ".join(busy))
    if reserved:
        if not many:
            clocks = times_text(next(iter(reserved.values())))
            parts.append("reserved until " + ", ".join(clocks) if clocks and clocks != ["unknown"] else "reserved")
        else:
            parts.append("reserved: " + ", ".join(named_entries(reserved)))
    if network:
        if not many:
            clocks = times_text(next(iter(network.values())))
            parts.append("network until " + ", ".join(clocks) if clocks and clocks != ["unknown"] else "network")
        else:
            parts.append("network: " + ", ".join(named_entries(network)))
    return "; ".join(parts)


def explain(facts, filters=None, unmatched=None):
    """A short why no candidate could take the call, for people reading a task or runner."""
    entries = reason_entries(facts)
    if entries:
        return format_reasons(entries)
    if unmatched is not None:
        return unmatched
    filters = filters or {}
    tags = filters.get("agent_tags") or []
    tag = filters.get("model_tag")
    if tags:
        return "no instance has tags " + ", ".join(tags)
    if tag:
        return f"no instance has model tag {tag}"
    return "no instance matches the call"


def choose_reasons(candidates, state, info, when, token=None, filters=None, unmatched=None):
    ranked, rows, times, facts = [], [], [], []
    for candidate in candidates:
        name, key = candidate.name, candidate.model
        inst, problem = candidate.inst, candidate.problem
        limits = effective(candidate.read(state), inst, when) if key else {}
        left, reset = limits.get("remaining"), limits.get("resets_at")
        active = [a for a in state["active"].values() if a["instance"] == name]
        reservation = state["reservations"].get(name)
        reasons, waits = [], []
        if problem:
            reasons.append("health")
        blocked = limits.get("exhausted") or low(left, inst["handoff_at"])
        retry = limits.get("retry_at") if blocked else None
        trial = bool(retry and not reset and timestamp(retry) <= when)
        limit_at = None
        if not trial and (blocked or reset):
            reasons.append("limit")
            if reset or retry:
                limit_at = timestamp(reset or retry)
                waits.append(limit_at)
        limit = inst["max_parallel"]
        parallel_full = limit is not None and len(active) >= limit
        same_session = any(a["session"] == info["session"] for a in active)
        trial_active = trial and any(a.get("trial") and a.get("provider") == candidate.provider
                                     and a.get("account") == inst.get("_account") for a in active)
        busy = None
        if parallel_full or same_session or trial_active:
            reasons.append("busy")
            if parallel_full:
                busy = f"{name} {len(active)}/{limit} (max_parallel)"
            elif same_session:
                busy = f"{name} (session already running)"
            else:
                busy = f"{name} (trial already running)"
        reserved_at = None
        if reservation and not candidate.claims(reservation, info, token, filters):
            reasons.append("reserved")
            reserved_at = timestamp(reservation["expires_at"])
            waits.append(reserved_at)
        priority = candidate.model_priority
        row = {"instance": name, "model": key, "remaining": left, "account": inst.get("_account"),
               "model_priority": priority, "priority": inst["priority"], "reasons": reasons, "trial": trial}
        if problem:
            row["detail"] = problem
        if waits:
            row["free_at"] = max(waits).isoformat()
            if not problem:
                times.append(max(waits))
        rows.append(row)
        facts.append({"name": name, "reasons": reasons, "problem": problem, "limit_at": limit_at,
                      "busy": busy, "reserved_at": reserved_at})
        if not reasons:
            ranked.append((priority, -left if left is not None else 1, inst["priority"], name, key))
    options = [(name, key) for *_, name, key in sorted(ranked)]
    entries = reason_entries(facts)
    free = min(times).isoformat() if times and not any_moment(entries) else None
    why = format_reasons(entries) if entries else explain((), filters, unmatched)
    return options, rows, free, why, entries


def choose(candidates, state, info, when, token=None, filters=None, unmatched=None):
    options, rows, free, why, _ = choose_reasons(candidates, state, info, when, token, filters, unmatched)
    return options, rows, free, why

