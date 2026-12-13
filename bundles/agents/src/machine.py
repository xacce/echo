"""Machine-wide admission and journal. Hold the store lock only for file transactions."""
import hashlib
import json
import os
from collections import deque
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import process, selection


class Rejected(ValueError):
    """A fixed diagnostic safe for the shared journal."""


def same_file(a, b):
    if not a or not b:
        return False
    if Path(a) == Path(b):
        return True
    try:
        return os.path.samefile(a, b)
    except FileNotFoundError:
        return False


def baseline(api, cwd):
    root = process.worktree(api, cwd)
    if not root:
        return {"root": None, "head": None, "status": None}
    head = api.git("rev-parse", "--verify", "HEAD", cwd=cwd, check=False)
    status = api.git("status", "--porcelain=v2", "--untracked-files=all", cwd=cwd)
    return {"root": root, "head": head or None, "status": status}


class Machine:
    def __init__(self, api):
        self.store = api.store("calls")
        self.busy = api.Busy

    def check_log(self, log):
        root = self.store.path.resolve()
        path = Path(log).resolve()
        if path.is_relative_to(root) and not path.is_relative_to(root / "logs"):
            raise Rejected("log must be outside the machine store or under its logs directory")
        if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
            raise Rejected("log must be a regular file without hard links")

    def event(self, event, **fields):
        """Under the store lock."""
        self.store.append("journal.jsonl", json.dumps({"at": selection.now().isoformat(), "event": event, **fields}))

    def read(self):
        path = self.store.path / "state.json"
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        for key in ("limits", "active", "reservations"):
            state.setdefault(key, {})
        return state

    def save(self, state):
        self.store.write("state.json", json.dumps(state))

    def session(self, sid, owner):
        if not sid:
            return None
        path = self.store.path / "sessions" / (sid + ".json")
        if not path.exists():
            raise Rejected("unknown echo session")
        record = json.loads(path.read_text(encoding="utf-8"))
        if any(record.get(k) != v for k, v in owner.items()):
            raise Rejected("session belongs to a different project, task or unit")
        return record

    def save_session(self, info, inst, sid, base):
        record = {**info, "instance": inst["name"], "type": inst["type"], "home": inst["home"],
                  "native": sid, "baseline": base, "account": inst.get("_account")}
        self.store.write(f"sessions/{info['session']}.json", json.dumps(record))

    def prune(self, state, when):
        for name, item in list(state["reservations"].items()):
            if selection.timestamp(item["expires_at"]) <= when:
                del state["reservations"][name]
                self.event("reservation_expired", **{**item, "instance": name})
        for key, item in list(state["active"].items()):
            try:
                with self.store.lock(key=key, wait=0):
                    # The client may die while its child still owns the working copy.
                    if item.get("launching"):
                        # The adapter had permission to spawn but never registered a PID.
                        # Reusing the place would risk two writers. Surface the ambiguity.
                        if not item.get("unconfirmed"):
                            item["unconfirmed"] = True
                            self.event("unconfirmed_start", **item)
                        continue
                    if process.running(item):
                        continue
                    del state["active"][key]
                    self.event("abandoned", **item)
            except self.busy:
                pass

    def recover(self, call, confirm):
        """Only the owner can disambiguate a lost launch with no registered process."""
        with self.store.lock():
            state = self.read()
            self.prune(state, selection.now())
            self.save(state)
            found = next(((k, a) for k, a in state["active"].items()
                          if a["call"] == call and a.get("unconfirmed")), None)
        if not found:
            raise Rejected("no unconfirmed launch for this call")
        key, item = found
        if not confirm([f"Release {item['instance']} for call {call}?", f"Log: {item['log']}",
                        "Continue only after verifying that the agent and its children have stopped."]):
            raise Rejected("owner declined recovery")
        with self.store.lock(), self.store.lock(key=key, wait=0):
            state = self.read()
            if state["active"].get(key) != item:
                raise Rejected("call changed during recovery")
            del state["active"][key]
            self.event("recovered", **item)
            self.save(state)

    def launching(self, key):
        with self.store.lock():
            state = self.read()
            state["active"][key]["launching"] = True
            self.save(state)

    def started(self, key, proc):
        with self.store.lock():
            state = self.read()
            state["active"][key].update(pid=proc.pid, birth=process.birth(proc.pid), pgid=process.group(proc),
                                        launching=False)
            self.save(state)

    @staticmethod
    def merge_polls(state, choice, previous, updates, when):
        seen = set()
        for candidate in choice.candidates.values():
            name, inst = candidate.name, candidate.inst
            key = name, candidate.provider
            if candidate.problem or not candidate.model:
                continue
            current = candidate.read(state)
            if (candidate.provider and current and current.get("binding") == selection.binding(inst)
                    and (current.get("account") or {}).get("id") and not inst["_account"].get("id")):
                candidate.problem = "previous provider connection could not be verified"
                continue
            if key in seen:
                continue
            seen.add(key)
            if current != candidate.read(previous):
                if not selection.matches(current, inst):
                    raise Rejected("account changed while polling")
                continue
            record = updates.get(name)
            if candidate.provider and not selection.matches(current, inst):
                record = selection.snapshot(choice.registry.adapters[name].limits(inst), when, inst)
            if record:
                candidate.write(state, selection.merge(current, record, inst, when, poll=True))
            record = candidate.read(state)
            if not selection.matches(record, inst):
                raise Rejected("account changed before launch")
            if record.get("exhausted") and not record.get("resets_at") and not record.get("retry_at"):
                # Older records predate the one-at-a-time recovery probe.
                start = selection.timestamp(record["checked_at"])
                record["retry_at"] = selection.retry_time(start, choice.registry.retry_seconds)

    @contextmanager
    def admission(self, choice, previous, updates, info, job):
        with ExitStack() as locks:
            with self.store.lock():
                self.check_log(job["log"])
                when = selection.now()
                state = self.read()
                self.prune(state, when)
                self.merge_polls(state, choice, previous, updates, when)
                options, rows, free = choice.choose(state, info, when)
                chosen = options[0] if options else None
                key = None
                if chosen:
                    name, model = chosen
                    for active in state["active"].values():
                        if (same_file(job["log"], active.get("log")) or same_file(job["log"], active.get("prompt_file"))
                                or same_file(job.get("prompt_file"), active.get("log"))):
                            raise Rejected("log conflicts with an active call")
                    prefix = hashlib.sha256(name.encode()).hexdigest()
                    index = 0
                    while f"{prefix}-{index}" in state["active"]:
                        index += 1
                    key = f"{prefix}-{index}"
                    locks.enter_context(self.store.lock(key=key, wait=0))
                    candidate = choice.candidates[chosen]
                    limits = candidate.read(state) or {}
                    row = next(r for r in rows if (r["instance"], r["model"]) == chosen)
                    state["active"][key] = {**info, "instance": name, "model": model, "account": row["account"],
                                            "provider": candidate.provider, "limit_account": limits.get("account"),
                                            "trial": limits.get("retry_at") if row["trial"] else None,
                                            "log": job["log"], "prompt_file": job.get("prompt_file")}
                self.event("selection", **info, candidates=rows, chosen=chosen, free_at=None if chosen else free)
                self.save(state)
            try:
                yield chosen, free, key
            finally:
                if key:
                    with self.store.lock():
                        state = self.read()
                        if not process.running(state["active"][key]):
                            del state["active"][key]
                        self.save(state)
                        locks.close()

    def finish(self, key, info, choice, kind, observed, *, success=False):
        """Merge the exit and compute the wait from the same snapshot, excluding our own slot."""
        with self.store.lock():
            state = self.read()
            when = selection.now()
            self.prune(state, when)
            active = state["active"].pop(key)
            name = active["instance"]
            candidate = choice.candidates[name, active["model"]]
            inst = candidate.inst
            current = candidate.read(state)
            if (observed and observed.get("remaining") is not None) or active.get("trial"):
                update = selection.snapshot(observed, when, inst)
                if update["account"] is None:
                    update["account"] = active["limit_account"]
                if (selection.matches(current, inst)
                        and current.get("account") == active["limit_account"] == update["account"]):
                    record = selection.after_exit(current, update, inst, when, kind, success,
                                                  active.get("trial"), choice.registry.retry_seconds)
                    candidate.write(state, record)
                else:
                    self.event("stale_exit", **info, instance=name, reason="account changed")
            free = None
            if kind == "limit":
                options, _, free = choice.choose(state, info, when)
                if options:
                    free = when.isoformat()
            self.event("classification", **info, kind=kind, resets_at=(observed or {}).get("resets_at"), free_at=free)
            state["active"][key] = active
            self.save(state)
            return free

    def journal(self, project, task, count):
        path = self.store.path / "journal.jsonl"
        with self.store.lock(shared=True):
            if not path.exists():
                return []
            size = path.stat().st_size
        recent = {}
        standalone = deque(maxlen=count)
        with path.open("rb") as stream:
            while stream.tell() < size:
                pos = stream.tell()
                row = json.loads(stream.readline())
                if task is not None and (row.get("task") != task or row.get("project") != project):
                    continue
                key = row.get("call")
                if row["event"] in ("reservation_expired", "recovered", "unconfirmed_start") and key not in recent:
                    standalone.append((pos, row))
                if row["event"] == "call":
                    recent[key] = []
                    if len(recent) > count:
                        del recent[next(iter(recent))]
                if key in recent:
                    recent[key].append((pos, row))
        records = [item for group in recent.values() for item in group]
        return [row for _, row in sorted([*records, *standalone])]
