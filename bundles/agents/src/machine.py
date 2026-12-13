"""Machine-wide admission and journal. Hold the store lock only for file transactions."""
import hashlib
import json
from contextlib import ExitStack, contextmanager

from . import selection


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
            raise ValueError(f"unknown echo session {sid!r}")
        record = json.loads(path.read_text(encoding="utf-8"))
        if any(record[k] != v for k, v in owner.items()):
            raise ValueError("session belongs to a different project or task")
        return record

    def prune(self, state, when):
        for name, item in list(state["reservations"].items()):
            if selection.timestamp(item["expires_at"]) <= when:
                del state["reservations"][name]
                self.event("reservation_expired", instance=name, **item)
        # One OS lock per parallel place, automatically released if its client dies.
        for key, item in list(state["active"].items()):
            try:
                with self.store.lock(key=key, wait=0):
                    del state["active"][key]
                    self.event("abandoned", **item)
            except self.busy:
                pass

    @contextmanager
    def admission(self, registry, pairs, health, previous, updates, info):
        with ExitStack() as locks:
            with self.store.lock():
                when = selection.now()
                state = self.read()
                self.prune(state, when)
                for name, record in updates.items():
                    # A concurrent exit or poll wins over an older observation.
                    if state["limits"].get(name) == previous.get(name):
                        state["limits"][name] = record
                owner = {k: info[k] for k in ("project", "task")}
                options, rows, free = selection.choose(registry, pairs, health, state, owner, info["session"], when)
                chosen = options[0] if options else None
                if chosen:
                    name, model = chosen
                    prefix = hashlib.sha256(name.encode()).hexdigest()
                    index = 0
                    while f"{prefix}-{index}" in state["active"]:
                        index += 1
                    key = f"{prefix}-{index}"
                    locks.enter_context(self.store.lock(key=key, wait=0))
                    state["active"][key] = {**info, "instance": name, "model": model}
                self.event("selection", **info, candidates=rows, chosen=chosen, free_at=None if chosen else free)
                self.save(state)
            try:
                yield chosen, free
            finally:
                if chosen:
                    with self.store.lock():
                        state = self.read()
                        state["active"].pop(key, None)
                        self.save(state)

    def journal(self, project, task, count):
        path = self.store.path / "journal.jsonl"
        with self.store.lock(shared=True):
            if not path.exists():
                return []
            with path.open(encoding="utf-8") as stream:
                records = [json.loads(line) for line in stream]
        ids = {}
        for row in records:
            if "call" in row and (task is None or (row.get("task") == task and row.get("project") == project)):
                ids[row["call"]] = None
        recent = set(list(ids)[-count:])
        return [r for r in records if r.get("call") in recent]
