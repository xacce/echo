"""Machine-wide admission and journal. Hold the store lock only for file transactions."""
import json
import os
import uuid
from collections import deque
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import process, selection, transport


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
        for key in ("limits", "active", "reservations", "pending"):
            state.setdefault(key, {})
        return state

    def save(self, state):
        self.store.write("state.json", json.dumps(state))

    def session(self, sid, owner, *, required=True):
        if not sid:
            return None
        path = self.store.path / "sessions" / (sid + ".json")
        if not path.exists():
            if required:
                raise Rejected("unknown echo session")
            return None
        record = json.loads(path.read_text(encoding="utf-8"))
        if any(record.get(k) != v for k, v in owner.items()):
            raise Rejected("session belongs to a different project, task or unit")
        return record

    def save_session(self, info, inst, sid, base):
        owner = {k: info[k] for k in ("project", "task", "unit")}
        previous = self.session(info["session"], owner, required=False)
        history = previous.get("history", []) if previous else []
        if previous and previous["instance"] != inst["name"]:
            history.append({"from": previous["instance"], "to": inst["name"], "at": selection.now().isoformat(),
                            "native": previous["native"], "call": info["call"]})
        record = {**info, "history": history, "host": inst["host"], "instance": inst["name"],
                  "type": inst["type"], "home": inst["home"], "native": sid,
                  "baseline": previous["baseline"] if previous else base,
                  "account": inst.get("_account"), "handler": inst["_handler"]}
        self.store.write(f"sessions/{info['session']}.json", json.dumps(record))

    def prune(self, state, when):
        changed = False
        for key in list(state["pending"]):
            try:
                with self.store.lock(key=key, wait=0):
                    del state["pending"][key]
                    changed = True
            except self.busy:
                pass
        for name, item in list(state["reservations"].items()):
            if selection.timestamp(item["expires_at"]) <= when:
                del state["reservations"][name]
                changed = True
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
                            changed = True
                            self.event("unconfirmed_start", **item)
                        continue
                    if process.running(item):
                        continue
                    del state["active"][key]
                    changed = True
                    self.event("abandoned", **item)
            except self.busy:
                pass

        return changed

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
            state["pending"].pop(key, None)
            state["active"][key]["launching"] = True
            self.save(state)

    def started(self, key, proc):
        with self.store.lock():
            state = self.read()
            state["active"][key].update(pid=proc.pid, birth=process.birth(proc.pid), pgid=process.group(proc),
                                        launching=False)
            self.save(state)

    @contextmanager
    def _request(self, choice, previous, updates, info, job, reserve=False, reservation=None):
        """The client owns this lock through process exit. Pool the keys across calls.
        The nonce fences late requests after timeout or reuse of the same key."""
        with ExitStack() as locks:
            with self.store.lock():
                when = selection.now()
                state = self.read()
                self.prune(state, when)
                choice.merge_polls(state, previous, updates, when)
                index = 0
                while f"client-{index}" in state["active"] or f"client-{index}" in state["pending"]:
                    index += 1
                key = f"client-{index}"
                locks.enter_context(self.store.lock(key=key, wait=0))
                token = uuid.uuid4().hex
                state["pending"][key] = {"token": token}
                self.save(state)
            try:
                request = {"op": "reserve" if reserve else "admit", "key": key, "token": token, "info": info,
                           "candidates": [c.wire() for c in choice.candidates.values()],
                           "seconds": choice.registry.reserve_seconds, "reservation": reservation,
                           "log": job.get("log"), "prompt_file": job.get("prompt_file")}
                try:
                    answer = transport.exchange(self.store.path, request)
                except transport.Unavailable as exc:
                    with self.store.lock():
                        self.event("broker_unavailable", **info, reason=str(exc))
                    answer = None
                if answer is None:
                    answer = self.decide(request)
                if "error" in answer:
                    raise Rejected(answer["error"])
                yield answer, key
            finally:
                with self.store.lock():
                    state = self.read()
                    state["pending"].pop(key, None)
                    if key in state["active"] and not process.running(state["active"][key]):
                        del state["active"][key]
                    self.save(state)
                    locks.close()

    @contextmanager
    def admission(self, choice, previous, updates, info, job, *, reservation=None):
        with self._request(choice, previous, updates, info, job, reservation=reservation) as (answer, key):
            chosen = answer["chosen"]
            yield (tuple(chosen) if chosen else None), answer["free_at"], key if chosen else None

    def reserve(self, choice, previous, updates, info):
        """Reserve the best filtered successor without starting it or moving the session."""
        with self._request(choice, previous, updates, info, {}, reserve=True) as (answer, _):
            return answer

    def release(self, info, token):
        with self.store.lock():
            state = self.read()
            self.prune(state, selection.now())
            for name, item in state["reservations"].items():
                if item.get("token") == token and selection.owns(item, info):
                    del state["reservations"][name]
                    self.event("reservation_released", **info, instance=name)
                    self.save(state)
                    return True
            self.save(state)
            return False

    def decide(self, request, *, broker=None):
        """Commit decision and receipt together. A lost reply can be recovered locally."""
        key, info = request["key"], request["info"]
        with self.store.lock():
            when = selection.now()
            state = self.read()
            changed = self.prune(state, when)
            pending = state["pending"].get(key)
            if not pending or pending["token"] != request["token"]:
                if changed:
                    self.save(state)
                return {"error": "expired broker request"}
            if "answer" not in pending:
                pending["answer"] = self._decide(state, request, info, when, broker)
                changed = True
            if changed:
                self.save(state)
            return pending["answer"]

    def _decide(self, state, request, info, when, broker):
        reserve = request["op"] == "reserve"
        candidates = [selection.Candidate(**row) for row in request["candidates"]]
        for c in candidates:
            if c.model and not c.problem and not selection.matches(c.current(state), c.inst):
                c.problem = "account changed before launch"
        if request["reservation"]:
            def reserved(c):
                item = state["reservations"].get(c.name, {})
                return (item.get("token") == request["reservation"] and c.model == item["model"]
                        and c.inst.get("_account") == item["account"] and selection.binding(c.inst) == item["binding"])
            candidates = [c for c in candidates if reserved(c)]
        options, rows, free = selection.choose(candidates, state, info, when)
        chosen = options[0] if options else None
        log, prompt = request["log"], request["prompt_file"]
        reason = None
        if chosen and not reserve:
            self.check_log(log)
            if any(same_file(log, a.get("log")) or same_file(log, a.get("prompt_file"))
                   or same_file(prompt, a.get("log")) for a in state["active"].values()):
                reason = "log conflicts with an active call"
                for row in rows:
                    if not row["reasons"]:
                        row["reasons"].append("log")
        if request["reservation"] and not chosen:
            reason = "reservation expired or target unavailable"
        if chosen and not reserve and any(a["session"] == info["session"] for a in state["active"].values()):
            reason = "session is still active on another instance"
        if reserve and any(selection.owns(r, info) for r in state["reservations"].values()):
            reason = "session already has a reservation"
        self.event("selection", **info, broker=broker, candidates=rows, chosen=None if reason else chosen,
                   free_at=None if chosen else free, reason=reason)
        if reason:
            return {"error": reason}
        answer = {"chosen": list(chosen) if chosen else None, "free_at": None if chosen else free}
        if not chosen:
            return answer
        name, model = chosen
        candidate = next(c for c in candidates if (c.name, c.model) == chosen)
        row = next(r for r in rows if (r["instance"], r["model"]) == chosen)
        item = {**info, "instance": name, "model": model, "account": row["account"],
                "host": candidate.inst["host"], "provider": candidate.provider}
        if reserve:
            item.update(token=request["token"], binding=selection.binding(candidate.inst),
                        expires_at=selection.retry_time(when, request["seconds"]))
            state["reservations"][name] = item
            self.event("reserved", **item)
            answer["reservation"] = item
        else:
            if state["reservations"].pop(name, None):
                self.event("reservation_consumed", **info, instance=name)
            limits = candidate.read(state) or {}
            state["active"][request["key"]] = {**item, "limit_account": limits.get("account"),
                                               "trial": limits.get("retry_at") if row["trial"] else None,
                                               "log": log, "prompt_file": prompt}
        return answer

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
                    candidate.write_exit(state, record)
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
                if row["event"] in ("reservation_expired", "recovered", "unconfirmed_start", "poll_failed") and key not in recent:
                    standalone.append((pos, row))
                if row["event"] == "call":
                    recent[key] = []
                    if len(recent) > count:
                        del recent[next(iter(recent))]
                if key in recent:
                    recent[key].append((pos, row))
        records = [item for group in recent.values() for item in group]
        return [row for _, row in sorted([*records, *standalone])]
