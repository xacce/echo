"""Machine-wide admission and journal. Hold the store lock only for file transactions."""
import json
import os
import re
import time
import uuid
from collections import deque
from pathlib import Path

from . import process, selection
from .registry import CONTRACT, digest, revision

LEASE_SECONDS = 90
DECISIONS = frozenset({"admit", "reserve", "handoff"})


def owner_of(info):
    return {k: info.get(k) for k in ("project", "task", "unit")}


def recoverable(item):
    return (item.get("unconfirmed") and item.get("launching") and not item.get("pid")
            and not process.running(item.get("client") or {}) and not process.running(item))


def same_call(item, info):
    return all(item.get(k) == info.get(k) for k in ("project", "task", "unit", "session", "call"))


class Rejected(ValueError):
    """A fixed diagnostic safe for the shared journal."""
    def __init__(self, reason, free_at=None, why=None, why_reasons=None):
        super().__init__(reason)
        self.free_at = free_at
        self.why = why
        self.why_reasons = why_reasons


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
        self.api = api
        self.poller = None
        try:
            self.store = api.store("calls")
        except api.EchoError as exc:
            if any(f"is format {version}," in str(exc) for version in (1, 2)):
                raise api.EchoError(
                    "finish or recover outstanding calls with the old set and let reservations expire, "
                    "then stop all runners and clients sharing ECHO_HOME, upgrade every project and "
                    "run agents upgrade --stopped once before restarting") from exc
            raise

    def check_log(self, log):
        root = self.store.path.resolve()
        path = Path(log).resolve()
        if path.is_relative_to(root) and not path.is_relative_to(root / "logs"):
            raise Rejected("log must be outside the machine store or under its logs directory")
        if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
            raise Rejected("log must be a regular file without hard links")

    def event(self, event, **fields):
        """Standalone diagnostic under the store lock, ordered after any interrupted commit."""
        self.load()
        self.store.append("journal.jsonl", json.dumps({"at": selection.now().isoformat(), "event": event, **fields}))

    @staticmethod
    def record(state, event, **fields):
        row = {"at": selection.now().isoformat(), "event": event, **fields}
        row.setdefault("event_id", uuid.uuid4().hex)
        state.setdefault("outbox", {}).setdefault("events", []).append(row)

    def read(self):
        path = self.store.path / "state.json"
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        for key in ("limits", "active", "reservations", "pending"):
            state.setdefault(key, {})
        return state

    def load(self):
        """Start a write transaction under the exclusive lock, finishing a dead writer's commit."""
        state = self.read()
        if "outbox" in state:
            self.publish(state)
        return state

    def journal_size(self):
        path = self.store.path / "journal.jsonl"
        return path.stat().st_size if path.exists() else 0

    def save(self, state):
        """The atomic state replacement commits the decision, session and journal batch together."""
        if "outbox" in state:
            state["outbox"]["offset"] = self.journal_size()
        self.store.write("state.json", json.dumps(state))
        if "outbox" in state:
            self.publish(state)

    def publish(self, state):
        batch = state["outbox"]
        if "session" in batch:
            session = batch["session"]
            self.store.write(f"sessions/{session['session']}.json", json.dumps(session))
        # No other writer can append before this batch is drained. Continue at the
        # exact byte offset even if the previous holder died partway through a line.
        data = b"".join((json.dumps(row) + "\n").encode() for row in batch.get("events", []))
        if data:
            with (self.store.path / "journal.jsonl").open("a+b") as stream:
                if stream.seek(0, os.SEEK_END) < batch["offset"]:
                    raise self.api.EchoError("agents journal truncated during publication")
                stream.seek(batch["offset"])
                prefix = stream.read(len(data) + 1)
                if not data.startswith(prefix):
                    raise self.api.EchoError("agents journal changed during publication")
                stream.write(data[len(prefix):])
        del state["outbox"]
        self.store.write("state.json", json.dumps(state))

    def session(self, sid, owner, *, required=True):
        if not sid:
            return None
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", sid):
            raise Rejected("invalid session")
        path = self.store.path / "sessions" / (sid + ".json")
        if not path.exists():
            if required:
                raise Rejected("unknown echo session")
            return None
        record = json.loads(path.read_text(encoding="utf-8"))
        if any(record.get(k) != v for k, v in owner.items()):
            raise Rejected("session belongs to a different project, task or unit")
        # Format 1 only supported local sessions and did not store host.
        record.setdefault("host", "local")
        return record

    def save_session(self, info, inst, sid, base, *, filters=None, interrupted=False, state=None, archive=None):
        owner = owner_of(info)
        previous = self.session(info["session"], owner, required=False)
        history = previous.get("history", []) if previous else []
        if previous and previous["instance"] != inst["name"]:
            history.append({"from": previous["instance"], "to": inst["name"], "at": selection.now().isoformat(),
                            "native": previous["native"], "call": info["call"]})
        record = {**info, "filters": filters, "interrupted": interrupted,
                  "archive": archive if archive is not None else (previous or {}).get("archive", {}),
                  "history": history, "host": inst["host"], "instance": inst["name"],
                  "type": inst["type"], "home": inst["home"], "native": sid,
                  "baseline": previous["baseline"] if previous else base,
                  "account": inst.get("_account"), "handler": inst["_handler"]}
        if state is None:
            self.store.write(f"sessions/{info['session']}.json", json.dumps(record))
        else:
            state.setdefault("outbox", {})["session"] = record

    def prune(self, state, when):
        changed = False
        for key, receipt in list(state["pending"].items()):
            if selection.timestamp(receipt["until"]) <= when:
                del state["pending"][key]
                changed = True
        for name, item in list(state["reservations"].items()):
            if selection.reservation_expired(item, when):
                del state["reservations"][name]
                changed = True
                self.record(state, "reservation_expired", **{**item, "instance": name})
        for key, item in list(state["active"].items()):
            if (selection.timestamp(item["lease_until"]) > when and process.running(item.get("client") or {})):
                continue
            if item.get("launching"):
                if not item.get("unconfirmed"):
                    item["unconfirmed"] = True
                    changed = True
                    self.record(state, "unconfirmed_start", **item)
                continue
            if process.running(item):
                continue
            del state["active"][key]
            changed = True
            self.record(state, "abandoned", **item)
        return changed

    def recover(self, call, confirm):
        """Only the owner can disambiguate a lost launch with no registered process."""
        with self.store.lock():
            state = self.load()
            self.prune(state, selection.now())
            self.save(state)
            found = next(((k, a) for k, a in state["active"].items()
                          if a["call"] == call and recoverable(a)), None)
        if not found:
            raise Rejected("no unconfirmed launch for this call")
        key, item = found
        if not confirm([f"Release {item['instance']} for call {call}?", f"Log: {item['log']}",
                        "Continue only after verifying that the agent and its children have stopped."]):
            raise Rejected("owner declined recovery")
        with self.store.lock():
            state = self.load()
            if state["active"].get(key) != item or not recoverable(item):
                raise Rejected("call changed during recovery")
            del state["active"][key]
            self.record(state, "recovered", **item)
            self.save(state)

    def snapshot(self):
        with self.store.lock(shared=True):
            return self.read()

    def dispatch(self, request, *, broker=None, prepared=None):
        """The only write interface used by clients, over TCP or in process."""
        op = request["op"]
        if op in DECISIONS:
            return self.decide(request, broker=broker, prepared=prepared)
        self.check_contract(request)
        info = request["info"]
        if op == "release":
            return {"released": self.release(info, request["token"])}
        with self.store.lock():
            state = self.load()
            if op == "event":
                if request["event"] == "call":
                    self.check_log(request["fields"]["config"]["log"])
                key = "event:" + request["id"]
                if key not in state["pending"]:
                    if selection.timestamp(request["until"]) <= selection.now():
                        raise Rejected("expired journal request")
                    self.record(state, request["event"], **info, event_id=request["id"], **request["fields"])
                    state["pending"][key] = {"until": request["until"]}
                    self.save(state)
                return {}
            if op == "session":
                owner = owner_of(info)
                return {"session": self.session(info["session"], owner)}
            key = request["key"]
            item = state["active"].get(key)
            if not item and op == "close":
                return {}
            if not item or not same_call(item, info):
                raise Rejected("unknown or expired agent lease")
            if op == "watch":
                return self.watch(state, item, request)
            if op in ("note", "note_check"):
                grant = state["reservations"].get(request["target"])
                valid = (grant and grant["token"] == request["token"] and same_call(grant, info)
                         and not selection.reservation_expired(grant, selection.now()) and self.current_source(grant))
                if valid and op == "note" and item.get("note") != request["path"]:
                    item["note"] = request["path"]
                    self.record(state, "note_requested", **info, instance=item["instance"], target=request["target"],
                                path=item["note"], method=request["method"])
                    self.save(state)
                return {"valid": bool(valid)}
            if op == "transfer":
                if process.running(item):
                    raise Rejected("source still running")
                item["transfer"] = request["files"]
                if "native" in item:
                    session = self.session(info["session"], owner_of(info))
                    session["transfer"] = item["transfer"]
                    session["archive"] = request["archive"]
                    state.setdefault("outbox", {})["session"] = session
                self.save(state)
                return {}
            if op == "restart":
                if item.get("attempt") == request["attempt"]:
                    return {}
                if process.running(item):
                    raise Rejected("agent still running")
                self.check_log(request["log"])
                for field in ("pid", "pgid", "birth", "recorded", "classification", "launching", "unconfirmed"):
                    item.pop(field, None)
                item.update(log=request["log"], attempt=request["attempt"])
                self.record(state, "restart", **info, instance=item["instance"], reason=request["reason"], log=item["log"])
            elif op == "close":
                if process.running(item):
                    item.pop("client", None)
                else:
                    del state["active"][key]
            elif op == "renew":
                item.pop("unconfirmed", None)
                item["lease_until"] = selection.retry_time(selection.now(), LEASE_SECONDS)
            elif op == "launching":
                if item.get("pid"):
                    raise Rejected("agent already started")
                item["launching"] = True
            elif op == "started":
                item.pop("unconfirmed", None)
                item.update(pid=request["pid"], birth=request["birth"], pgid=request["pgid"], launching=False)
            elif op in ("start", "confirm", "exit"):
                # Repeated delivery of a lifecycle message must not rewrite a newer session.
                if op in item.get("recorded", []):
                    return {}
                sid = request["native"]
                fields = ({"log": item["log"], "account": item["account"]} if op == "start"
                          else {"code": request["code"]} if op == "exit" else {})
                if (sid or request.get("interrupted")) and not request.get("provisional"):
                    inst = self.admitted(item).inst
                    self.save_session(info, inst, sid, request["baseline"], filters=item["filters"],
                                      interrupted=True, state=state, archive=request.get("archive"))
                    item["native"] = sid
                    item.pop("incoming", None)
                self.record(state, op, **info, instance=item["instance"], native=sid, **fields)
                item.setdefault("recorded", []).append(op)
            elif op == "finish":
                if "classification" not in item:
                    item["classification"] = self.finish(state, key, info, request)
                    if item.get("native") and (request["success"] or request.get("archive")):
                        session = self.session(info["session"], owner_of(info))
                        session["interrupted"] = not request["success"]
                        if request.get("archive"):
                            session["archive"] = request["archive"]
                        state.setdefault("outbox", {})["session"] = session
                self.save(state)
                return item["classification"]
            else:
                raise Rejected("unknown broker operation")
            self.save(state)
            return {}

    def watch(self, state, item, request):
        """A live stream or an offline measurement can trigger the same decision as a poll."""
        source = self.admitted(item)
        inst = source.inst
        when = selection.now()
        current = source.read(state)
        observed = request.get("observed")
        poll = "previous" in request
        if observed and (not poll or current == request["previous"]):
            update = selection.snapshot(observed, when, inst)
            if selection.matches(current, inst) and update["account"] == current["account"]:
                record = selection.merge(current, update, inst, when, poll=poll)
                source.write_exit(state, selection.schedule_trial(record, inst, when, item["retry_seconds"]))
                self.save(state)
        limits = selection.effective(source.read(state), inst, when)
        trial = item.get("trial")
        if trial and limits.get("retry_at") == trial and not observed:
            return {"due": False}
        return {"due": self.below_threshold(source, state, when)}

    @staticmethod
    def below_threshold(source, state, when):
        limits = selection.effective(source.read(state), source.inst, when)
        return bool(limits.get("exhausted") or limits.get("resets_at")
                    or selection.low(limits.get("remaining"), source.inst["handoff_at"]))

    def release(self, info, token):
        with self.store.lock():
            state = self.load()
            self.prune(state, selection.now())
            for name, item in state["reservations"].items():
                if token and item.get("token") == token and selection.owns(item, info):
                    del state["reservations"][name]
                    self.record(state, "reservation_released", **info, instance=name)
                    self.save(state)
                    return True
            self.save(state)
            return False

    def current_source(self, grant):
        """A live handoff can precede the first native session id, including on resume."""
        if "source_call" not in grant:
            return False
        session = self.session(grant["session"], owner_of(grant), required=False)
        call = session["call"] if session else None
        return call == grant["source_call"] or ("before_start" in grant and call == grant["before_start"])

    def receipt(self, state, request, when):
        """Only replay a positive answer while it still grants exactly the same right."""
        key = request["id"]
        if selection.timestamp(request["until"]) <= when:
            return {"error": "expired broker request"}
        saved = state["pending"].get(key)
        if not saved:
            return None
        if saved.get("fingerprint") != digest(request):
            return {"error": "broker request id reused"}
        answer = saved["answer"]
        grant = answer.get("reservation")
        if grant and (selection.reservation_expired(grant, when)
                      or state["reservations"].get(grant["instance"]) != grant or not self.current_source(grant)):
            return {"error": "reservation expired or superseded"}
        if answer.get("key") and answer["key"] not in state["active"]:
            return {"error": "agent lease already closed"}
        return answer

    @staticmethod
    def check_contract(request):
        contract = request.get("contract", 2)
        if contract != CONTRACT:
            raise Rejected(f"incompatible agents contracts (client {contract}, broker {CONTRACT})")

    def decide(self, request, *, broker=None, prepared=None):
        """Probe outside the transaction. Recheck both the receipt and registry under lock."""
        self.check_contract(request)
        with self.store.lock():
            state = self.load()
            when = selection.now()
            cached = self.receipt(state, request, when)
            if cached is not None:
                if self.prune(state, when):
                    self.save(state)
                    cached = self.receipt(state, request, when)
                return cached
        if prepared:
            registry = prepared.registry
        elif self.poller:
            registry = self.poller.registry()
        else:
            registry = None  # Lost the broker before commit. Fence the old request and prepare locally.
        problems = {}
        if self.poller and registry.version == request["version"]:
            problems = self.poller.for_call(registry, request["facts"], state, when,
                                            request.get("reservation"), request.get("deadline"), request.get("resume"),
                                            ready=lambda found: self.takes(request, registry, found))
        with self.store.lock():
            when = selection.now()
            state = self.load()
            changed = self.prune(state, when)
            answer = self.receipt(state, request, when)
            if answer is None:
                fingerprint = digest(request)
                if not registry or registry.version != revision(self.api):
                    answer = {"retry": True}
                elif registry.version != request["version"]:
                    if registry.settings_id == request["settings"]:
                        raise Rejected(f"incompatible agents defaults under contract {CONTRACT} "
                                       f"(client {request['version'][:12]}, broker {registry.version[:12]})")
                    answer = {"retry": True}
                else:
                    if prepared:
                        prepared.merge(state, when)
                        request = dict(request, facts=prepared.facts())
                    answer = self._decide(state, request, registry, problems, when, broker)
                state["pending"][request["id"]] = {"until": request["until"], "answer": answer,
                                                  "fingerprint": fingerprint}
                changed = True
            if changed:
                self.save(state)
            return answer

    def takes(self, request, registry, problems):
        """Whether a candidate can take the call now, so the decision need not wait for the other polls."""
        state = self.snapshot()  # with what the finished polls have published
        request = dict(request, filters=selection.filters(request["filters"]))
        token = request.get("reservation")
        options = selection.choose(list(self.candidates(state, request, registry, problems)), state, request["info"],
                                   selection.now(), token, request["filters"])[0]
        return any(not token or state["reservations"].get(name, {}).get("token") == token for name, _ in options)

    def candidates(self, state, request, registry, problems):
        info = request["info"]
        session = None
        if request.get("resume"):
            session = self.session(info["session"], owner_of(info))
            if session["call"] != request["resume"]:
                raise Rejected("session changed during admission")
        filters = request["filters"]
        if request.get("reservation"):
            grant = next((r for r in state["reservations"].values()
                          if r.get("token") == request["reservation"]), None)
            if not grant or grant.get("filters") != filters or not self.current_source(grant):
                return
            filters = grant["filters"]
        allowed = set(registry.candidates(filters, session))
        for row in request["facts"]:
            name, model = row["name"], row["model"]
            if (name, model) not in allowed or name == request.get("source"):
                continue
            inst = dict(registry.instances[name])
            inst.update({k: v for k, v in row["identity"].items() if k in ("_account", "_handler")})
            failure = problems.get(name, {})
            problem = row["problem"] or failure.get(model) or failure.get(None, "")
            if session and inst.get("_handler") != session.get("handler"):
                problem = "session handler changed or cannot be verified"
            if inst["host"] != "local":
                problem = "remote host unavailable"
            priority = registry.priority(model, filters.get("model_tag")) if model else 0
            inst["_model"] = registry.models[model]["runs_on"][inst["type"]] if model else None
            c = selection.Candidate(name, model, inst, problem, row["provider"], priority,
                                    session_account_changed=row.get("session_account_changed", False))
            if model and not problem:
                record = c.current(state)
                if not selection.matches(record, inst):
                    c.problem = "account changed before launch"
                else:
                    inst.setdefault("_account", record.get("account"))
                    c.check_session_account(session)
            yield c

    def handoff_due(self, state, request, registry, when):
        item = state["active"].get(request["key"])
        if (not item or not same_call(item, request["info"]) or item["instance"] != request["source"]
                or item["filters"] != request["filters"]):
            raise Rejected("handoff requires the active call and its original filters")
        source = self.admitted(item)
        if not source.model:
            return False
        if (item.get("transfer") or item.get("incoming")) and not process.running(item):
            return True
        if item.get("classification", {}).get("kind") in ("limit", "network"):
            return True
        current = registry.instances.get(source.name)
        if not current or selection.binding(current) != selection.binding(source.inst):
            return False
        source.inst["handoff_at"] = current["handoff_at"]
        return self.below_threshold(source, state, when)

    def _decide(self, state, request, registry, problems, when, broker):
        info, key = request["info"], request["id"]
        reserve = request["op"] != "admit"
        request = dict(request, filters=selection.filters(request["filters"]))
        if request["op"] == "reserve":
            if any(a["session"] == info["session"] for a in state["active"].values()):
                raise Rejected("a live session must request handoff through its lease")
            session = self.session(info["session"], owner_of(info))
            redirect = request.get("redirect")
            if redirect:
                receipt = state["pending"].get(redirect, {}).get("answer", {})
                if (receipt.get("redirect") != redirect or receipt.get("generation") != session["call"]
                        or receipt.get("session") != info["session"] or receipt.get("call") != info["call"]):
                    raise Rejected("session changed during redirection")
            if (not (session.get("interrupted") or redirect) or session["instance"] != request["source"]
                    or session.get("filters") != request["filters"]):
                raise Rejected("reservation requires an interrupted session and its original filters")
        if request["op"] == "handoff" and not self.handoff_due(state, request, registry, when):
            self.record(state, "handoff_skipped", **info, reason="source has quota")
            return {"chosen": None, "free_at": None}
        candidates = list(self.candidates(state, request, registry, problems))
        token = request.get("reservation")
        unmatched = None
        if not candidates:
            session = self.session(info["session"], owner_of(info)) if request.get("resume") else None
            if session:
                unmatched = registry.unmatched(request["filters"], only=session["instance"])
            else:
                unmatched = registry.unmatched(request["filters"])
            if unmatched is None:
                unmatched = ""
        options, rows, free, why, why_reasons = selection.choose_reasons(
            candidates, state, info, when, token, request["filters"], unmatched)
        if token:
            options = [pair for pair in options if state["reservations"].get(pair[0], {}).get("token") == token]
        chosen = options[0] if options else None
        log, prompt = request["log"], request["prompt_file"]
        reason = None
        replacing = request.get("key") if token else None
        if replacing:
            old = state["active"].get(replacing)
            if (not old or not same_call(old, info) or old["filters"] != request["filters"]
                    or process.running(old) or not (old.get("transfer") or old.get("incoming"))):
                raise Rejected("cannot replace active source")
        if request.get("deadline") is not None and time.monotonic() >= request["deadline"]:
            return {"error": "call deadline exceeded"}
        if token and request.get("checking"):
            self.record(state, "recipient_checked", **info, chosen=chosen, candidates=rows, why=None if chosen else why,
                        why_reasons=None if chosen else why_reasons)
            if chosen:
                return {"chosen": list(chosen)}
            return {"error": "reservation expired or target unavailable", "free_at": free, "why": why,
                    "why_reasons": why_reasons}
        if chosen and not reserve:
            self.check_log(log)
            if any(same_file(log, a.get("log")) or same_file(log, a.get("prompt_file"))
                   or same_file(prompt, a.get("log")) for a in state["active"].values()):
                reason = "log conflicts with an active call"
                for row in rows:
                    if not row["reasons"]:
                        row["reasons"].append("log")
        if token and not chosen:
            reason = "reservation expired or target unavailable"
        if chosen and not reserve and any(a["session"] == info["session"] and k != replacing
                                          for k, a in state["active"].items()):
            reason = "session is still active on another instance"
        if reserve and any(selection.owns(r, info) for r in state["reservations"].values()):
            reason = "session already has a reservation"
        self.record(state, "selection", **info, broker=broker, candidates=rows, chosen=None if reason else chosen,
                   free_at=None if chosen else free, reason=reason, why=None if chosen else why,
                   why_reasons=None if chosen else why_reasons)
        if reason:
            return {"error": reason, "free_at": free, "why": why, "why_reasons": why_reasons}
        answer = {"chosen": list(chosen) if chosen else None, "free_at": None if chosen else free}
        if not chosen:
            answer["why"] = why
            answer["why_reasons"] = why_reasons
            if request.get("resume") and not reserve:
                if any(c.session_account_changed for c in candidates):
                    answer["reason"] = "session_account_changed"
                    return answer
                answer.update(redirect=key, generation=request["resume"], session=info["session"], call=info["call"])
                # Only the store owner knows the account for a limits-only adapter.
                prior = self.session(info["session"], owner_of(info))
                for c in candidates:
                    if (not c.problem and c.name == prior["instance"] and c.inst["type"] == prior["type"]
                            and c.inst["home"] == prior["home"] and c.inst["host"] == prior["host"]
                            and c.inst.get("_handler") == prior.get("handler")
                            and c.inst.get("_account") == prior.get("account")):
                        answer["readable"] = [c.name, c.model]
                        break
            return answer
        name, model = chosen
        candidate = next(c for c in candidates if (c.name, c.model) == chosen)
        row = next(r for r in rows if (r["instance"], r["model"]) == chosen)
        item = {**info, "instance": name, "model": model, "account": row["account"],
                "host": candidate.inst["host"], "provider": candidate.provider}
        if reserve:
            if request["op"] == "reserve":
                item["source_call"] = session["call"]
            else:
                # Start and exit may both report native ids for this same call.
                item["source_call"] = info["call"]
                if not state["active"][request["key"]].get("native"):
                    prior = self.session(info["session"], owner_of(info), required=False)
                    item["before_start"] = prior["call"] if prior else None
            item.update(candidate.reservation(request["filters"]), token=uuid.uuid4().hex,
                        issued_at=when.isoformat(), issued_monotonic=time.monotonic(),
                        expires_at=selection.retry_time(when, registry.reserve_seconds))
            state["reservations"][name] = item
            self.record(state, "reserved", **item)
            answer["reservation"] = item
        else:
            if token:
                if replacing:
                    del state["active"][replacing]
                item["incoming"] = True
                del state["reservations"][name]
                self.record(state, "reservation_consumed", **info, instance=name, token=token)
            else:
                for target, grant in list(state["reservations"].items()):
                    if grant.get("session") and selection.owns(grant, info):
                        del state["reservations"][target]
                        self.record(state, "reservation_superseded", **info, instance=target, token=grant["token"])
            limits = candidate.read(state) or {}
            state["active"][key] = {**item, "limit_account": limits.get("account"),
                                    "trial": limits.get("retry_at") if row["trial"] else None,
                                    "log": log, "prompt_file": prompt, "client": request["client"],
                                    "lease_until": selection.retry_time(when, LEASE_SECONDS),
                                    "filters": request["filters"], "retry_seconds": registry.retry_seconds,
                                    "policy": [c.policy() for c in candidates]}
            answer.update(key=key, account=row["account"])
        return answer

    @staticmethod
    def admitted(item):
        row = next(r for r in item["policy"] if r["name"] == item["instance"] and r["model"] == item["model"])
        # The frozen policy stores the instance name once, at the candidate level.
        return selection.Candidate(**{**row, "inst": dict(row["inst"], name=row["name"])})

    def finish(self, state, key, info, request):
        kind, observed, success = request["kind"], request["observed"], request["success"]
        when = selection.now()
        active = state["active"].pop(key)
        self.prune(state, when)
        name = active["instance"]
        candidate = self.admitted(active)
        inst = candidate.inst
        current = candidate.read(state)
        if (observed and observed.get("remaining") is not None) or active.get("trial"):
            update = selection.snapshot(observed, when, inst)
            if update["account"] is None:
                update["account"] = active["limit_account"]
            if (selection.matches(current, inst)
                    and current.get("account") == active["limit_account"] == update["account"]):
                record = selection.after_exit(current, update, inst, when, kind, success,
                                              active.get("trial"), active["retry_seconds"])
                candidate.write_exit(state, record)
            else:
                self.record(state, "stale_exit", **info, instance=name, reason="account changed")
        free, why, why_reasons = None, None, []
        if kind == "limit":
            options, _, free, _, entries = selection.choose_reasons(
                (selection.Candidate(**r) for r in active["policy"]), state, info, when)
            why_reasons = [entry for entry in entries if entry.get("instance") == name]
            why = selection.format_reasons(why_reasons) or None
            if options:
                free = when.isoformat()
        self.record(state, "classification", **info, instance=name, kind=kind,
                    resets_at=(observed or {}).get("resets_at"), free_at=free)
        state["active"][key] = active
        limits = selection.effective(candidate.read(state), inst, when)
        return {"free_at": free, "kind": kind, "why": why, "why_reasons": why_reasons,
                "source_free_at": limits.get("resets_at") or limits.get("retry_at")}

    def journal(self, project, task, count):
        path = self.store.path / "journal.jsonl"
        with self.store.lock():
            self.load()
            if not path.exists():
                return []
            size = path.stat().st_size
        recent = {}
        seen = {}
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
                if row["event"] == "call" and key not in recent:
                    recent[key] = []
                    seen[key] = set()
                    if len(recent) > count:
                        oldest = next(iter(recent))
                        del recent[oldest], seen[oldest]
                if key in recent:
                    if event_id := row.get("event_id"):
                        if event_id in seen[key]:
                            continue
                        seen[key].add(event_id)
                    recent[key].append((pos, row))
        records = [item for group in recent.values() for item in group]
        return [row for _, row in sorted([*records, *standalone])]
