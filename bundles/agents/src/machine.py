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
    root = api.git("rev-parse", "--show-toplevel", cwd=cwd, check=False)
    if not root:
        return {"root": None, "head": None, "status": None}
    head = api.git("rev-parse", "--verify", "HEAD", cwd=cwd, check=False)
    status = api.git("status", "--porcelain=v2", "--untracked-files=all", cwd=cwd)
    return {"root": root, "head": head or None, "status": status}


class Machine:
    def __init__(self, api):
        self.store = api.store("calls")
        self.busy = api.Busy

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

    def launching(self, key):
        with self.store.lock():
            state = self.read()
            state["active"][key]["launching"] = True
            self.save(state)

    def started(self, key, proc):
        with self.store.lock():
            state = self.read()
            state["active"][key].update(pid=proc.pid, birth=process.birth(proc.pid), launching=False)
            self.save(state)

    @staticmethod
    def merge_polls(state, registry, previous, updates, when):
        for name, record in updates.items():
            inst = registry.instances[name]
            current = state["limits"].get(name)
            if current == previous.get(name):
                state["limits"][name] = selection.merge(current, record, inst, when, poll=True)
            elif not selection.matches(current, inst):
                raise Rejected("account changed while polling")

    @contextmanager
    def admission(self, registry, pairs, health, previous, updates, info, job):
        with ExitStack() as locks:
            with self.store.lock():
                when = selection.now()
                state = self.read()
                self.prune(state, when)
                self.merge_polls(state, registry, previous, updates, when)
                for name, _ in pairs:
                    record = state["limits"].get(name)
                    if record != previous.get(name) and name not in updates and not health[name]:
                        if not selection.matches(record, registry.instances[name]):
                            raise Rejected("account changed before launch")
                options, rows, free = selection.choose(registry, pairs, health, state, info, info["session"], when)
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
                    account = next(r["account"] for r in rows if (r["instance"], r["model"]) == chosen)
                    state["active"][key] = {**info, "instance": name, "model": model, "account": account,
                                            "limit_account": state["limits"].get(name, {}).get("account"),
                                            "log": job["log"], "prompt_file": job.get("prompt_file")}
                self.event("selection", **info, candidates=rows, chosen=chosen, free_at=None if chosen else free)
                self.save(state)
            try:
                yield chosen, free, key
            finally:
                if key:
                    with self.store.lock():
                        state = self.read()
                        state["active"].pop(key, None)
                        self.save(state)
                        locks.close()

    def finish(self, key, info, registry, pairs, health, kind, observed):
        """Merge the exit and compute the wait from the same snapshot, excluding our own slot."""
        with self.store.lock():
            state = self.read()
            when = selection.now()
            self.prune(state, when)
            active = state["active"].pop(key)
            name = active["instance"]
            inst = registry.instances[name]
            current = state["limits"].get(name)
            if observed and observed.get("remaining") is not None:
                update = selection.snapshot(observed, when, inst)
                if update["account"] is None:
                    update["account"] = active["limit_account"]
                update["exhausted"] = kind == "limit"
                if (selection.matches(current, inst)
                        and current.get("account") == active["limit_account"] == update["account"]):
                    state["limits"][name] = selection.merge(current, update, inst, when, poll=False)
                else:
                    self.event("stale_exit", **info, instance=name, reason="account changed")
            free = None
            if kind == "limit":
                options, _, free = selection.choose(registry, pairs, health, state, info, info["session"], when)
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
        reservations = deque(maxlen=count)
        with path.open("rb") as stream:
            while stream.tell() < size:
                pos = stream.tell()
                row = json.loads(stream.readline())
                if task is not None and (row.get("task") != task or row.get("project") != project):
                    continue
                key = row.get("call")
                if row["event"] == "reservation_expired" and key not in recent:
                    reservations.append((pos, row))
                if row["event"] == "call":
                    recent[key] = []
                    if len(recent) > count:
                        del recent[next(iter(recent))]
                if key in recent:
                    recent[key].append((pos, row))
        records = [item for group in recent.values() for item in group]
        return [row for _, row in sorted([*records, *reservations])]
