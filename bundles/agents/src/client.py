"""One local invocation. Units use call(config, api=api), or call(config) from a project.

In ECHO_HOME/settings.json, set agents.instances to a map of names to entries such as
{"type": "claude", "home": "~/.claude", "tags": ["work"]}. Optional agents.models replaces
the default map in unit.json; a model's tags are a list or {tag: priority}: for the call's
model_tag the model with the smaller priority goes first, the next while it is limited or
busy (a listed tag ranks 100). Instance home is the CLI configuration directory for Claude
and Codex, the XDG data root for OpenCode. A script uses command="<unit> <command> [args]";
without max_parallel a script instance has no parallel limit, while model instances default to
max_parallel 1 and an explicit max_parallel holds for either.

agents call --config FILE takes e.g. {"agent_tags":["work"], "model_tag":"high",
"prompt_file":"job.md", "tools":false}. Omit model_tag for a modelless adapter.
Tool jobs return the final reply on success. Spend covers all recorded attempts.
network_retries can override the machine default per call. The runner passes its
own retry budget so a network error does not start two separate retry loops.
The result names the registry model. Pass session back with the same project and task
and a new message to continue. With no available instance, free_at is the earliest
known release in UTC, or null, and why says briefly why no instance could take the call.
Unknown quota ranks after known quota at equal model priority. The CLI exit code is the
result's code.

Claude supports tools=false; OpenCode runs it as an agent with every permission denied; Codex
keeps its tools but runs where none can act (read-only, no user config, code features off). OpenCode uses one active connection of the model's provider.
Without a connection id it can start a session, but cannot verify it for resume.
After a limit with no reset time one call may try again after retry_seconds (default 900).
Use agents status to check occupancy. If a client disappeared before registering a PID,
verify that its tree is gone before running agents recover CALL_ID as owner.
"""
import json
import math
import os
import re
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from . import adapters, process, polling, selection
from .supervision import Supervisor
from .transfer import Transfer
from .adapters.common import Failure
from .machine import Machine, Rejected, baseline, same_file
from .channel import Channel
from .registry import Registry, tags
from .process import TIMEOUT_CODE, stop

IGNORED_CHANGES = ("_echo/data/",)


def normalize(config, root):
    if not isinstance(config, dict):
        raise ValueError("call: expected a JSON object")
    allowed = {"agent_tags", "model_tag", "prompt_file", "message", "cwd", "log", "tools",
               "job", "env", "timeout", "session", "task", "build", "ttl", "network_retries"}
    unknown = config.keys() - allowed
    if unknown:
        raise ValueError(f"call: unknown fields {', '.join(sorted(unknown))}")
    job = {"tools": True, "message": "", "env": {}, "agent_tags": [], **config}
    tags(job["agent_tags"], "agent_tags")
    for key in ("model_tag", "session", "message", "ttl"):
        value = job.get(key)
        if value is not None and (not isinstance(value, str) or (key != "message" and not value.strip())):
            raise ValueError(f"{key}: expected a string")
    if job.get("session") and not re.fullmatch("[0-9a-f]{32}", job["session"]):
        raise ValueError("session: expected an echo session id")
    if job.get("task") is not None and type(job["task"]) is not int:
        raise ValueError("task: expected an integer")
    if type(job["tools"]) is not bool:
        raise ValueError("tools: expected true or false")
    job["job"] = process.job_kind(job)
    if not isinstance(job["env"], dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                   for k, v in job["env"].items()):
        raise ValueError("env: expected an object of strings")
    if "network_retries" in job and (type(job["network_retries"]) is not int or job["network_retries"] < 0):
        raise ValueError("network_retries: expected a nonnegative integer")
    timeout = job.get("timeout")
    if timeout is not None and (type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0):
        raise ValueError("timeout: expected positive seconds or null")
    for key in ("cwd", "log", "prompt_file", "build"):
        if job.get(key) is not None:
            if not isinstance(job[key], (str, Path)) or not str(job[key]).strip():
                raise ValueError(f"{key}: expected a path")
            job[key] = str(Path(job[key]).resolve())
    job["cwd"] = job.get("cwd") or str(root)
    if not Path(job["cwd"]).is_dir():
        raise ValueError(f"cwd: no directory {job['cwd']}")
    if not job.get("session") and (not job.get("prompt_file") or not Path(job["prompt_file"]).is_file()):
        raise ValueError("prompt_file: a new session needs a readable prompt file")
    if same_file(job.get("log"), job.get("prompt_file")):
        raise ValueError("log and prompt_file must be different files")
    return job


@dataclass
class Admission:
    choice: selection.Selection
    answer: dict
    job: dict
    native: str | None
    incoming: bool = False

    @property
    def candidate(self):
        return self.choice.candidates[tuple(self.answer["chosen"])]


def earliest(*pairs):
    chosen = (None, None)
    for until, why in pairs:
        if until and (chosen[0] is None or selection.timestamp(until) < selection.timestamp(chosen[0])):
            chosen = (until, why)
    return chosen


class Invocation:
    """One echo call. Every change of instance goes through the broker's selection policy."""
    def __init__(self, channel, job, session, result, progress):
        self.progress = progress
        self.last_progress = None
        self.channel, self.job, self.session, self.result = channel, job, session, result
        self.skipped = set()
        self.network_until = {}
        self.leases = ExitStack()
        self.active = None
        self.redirect = self.grant = self.target = self.transfer = self.wait_until = None
        self.deadline = channel.deadline
        self.source_entries, self.source_raw = [], []
        self.alternative_entries, self.alternative_raw = [], []
        self.rejected_entries = {}

    def announce(self):
        if self.progress:
            row = {key: self.result[key] for key in ("instance", "model", "session", "log")}
            if row != self.last_progress:
                self.progress(row)
                self.last_progress = row

    def account(self, spend):
        """One client result covers all its attempts, including the note-only turn."""
        if spend is None:
            return
        if not isinstance(spend, dict):
            spend = {"error": "invalid spend report"}
        total = self.result.setdefault("spend", {})
        if "error" in spend:
            self.result["spend"] = spend
        elif "error" not in total:
            for field, value in spend.items():
                if value is None:
                    total.setdefault(field, None)
                elif isinstance(value, (int, float)):
                    total[field] = (total.get(field) or 0) + value

    def own(self, answer):
        # Admission has already swapped leases in the store. Start protecting
        # the new key before publication, cleanup or any other fallible work.
        previous, self.leases = self.leases, ExitStack()
        self.active = answer["key"]
        try:
            self.leases.enter_context(self.channel.lease(self.active))
        except BaseException:
            self.channel.send("close", key=self.active)
            raise
        finally:
            previous.close()

    def accepted(self, name):
        self.transfer.commit()
        self.skipped = {name}
        self.wait_until = None
        self.source_entries, self.source_raw = [], []
        self.alternative_entries, self.alternative_raw = [], []
        self.rejected_entries = {}
        self.rejected_entries = {}

    @staticmethod
    def _entries(answer):
        if not isinstance(answer, dict):
            return None
        entries = answer.get("why_reasons")
        if isinstance(entries, list):
            return [dict(entry) for entry in entries if isinstance(entry, dict)]
        return None

    @staticmethod
    def _add_raw(target, why):
        if not isinstance(why, str):
            return
        for part in why.split("; "):
            part = part.strip()
            if part and part not in target:
                target.append(part)

    def set_source(self, answer):
        entries = self._entries(answer)
        self.source_entries = entries or []
        self.source_raw = []
        if not entries:
            if isinstance(answer, dict):
                self._add_raw(self.source_raw, answer.get("why"))
            else:
                self._add_raw(self.source_raw, answer)

    def add_source(self, answer):
        """Keep prior source reasons through an unconfirmed exit, combining its own reason."""
        entries = self._entries(answer)
        if entries:
            self.source_entries.extend(entries)
        elif isinstance(answer, dict):
            self._add_raw(self.source_raw, answer.get("why"))
        else:
            self._add_raw(self.source_raw, answer)

    def set_alternatives(self, answer):
        entries = self._entries(answer)
        self.alternative_entries = entries or []
        self.alternative_raw = []
        for name in {entry.get("instance") for entry in self.alternative_entries}:
            if isinstance(name, str):
                self.rejected_entries.pop(name, None)
        if not entries:
            if isinstance(answer, dict):
                self._add_raw(self.alternative_raw, answer.get("why"))
            else:
                self._add_raw(self.alternative_raw, answer)

    def add_rejected(self, name, answer):
        entries = self._entries(answer)
        if entries:
            own = [entry for entry in entries if entry.get("instance") in (name, None)]
            self.rejected_entries[name] = own or entries

    def wait_entries(self):
        now = selection.now()
        self.network_until = {name: end for name, end in self.network_until.items()
                              if selection.timestamp(end) > now}
        network = [{"instance": name, "reason": "network", "until": end}
                   for name, end in self.network_until.items()]
        rejected = [entry for name, entries in self.rejected_entries.items()
                    if name in self.skipped for entry in entries]
        return self.source_entries + self.alternative_entries + rejected + network

    def free_at(self):
        """When to ask again; None (soon, the time unknown) while a candidate is only busy. A network pause keeps its
        own short time: asking sooner would skip it."""
        entries = self.wait_entries()
        if selection.any_moment(entries) and not any(entry.get("reason") == "network" for entry in entries):
            return None
        return self.wait_until

    def wait_why(self):
        text = selection.format_reasons(self.wait_entries())
        raw = []
        for part in [*self.source_raw, *self.alternative_raw]:
            if part not in raw and part != text:
                raw.append(part)
        return "; ".join([part for part in (text, *raw) if part]) or None

    def earliest_wait(self, available, why=None):
        """Keep the earliest release time; the reasons themselves come from the source and latest reservation."""
        if available and (self.wait_until is None
                          or selection.timestamp(available) < selection.timestamp(self.wait_until)):
            self.wait_until = available
        if why:
            self._add_raw(self.source_raw, why)
        return self.wait_until

    def expired(self):
        return self.deadline is not None and time.monotonic() >= self.deadline

    def release(self):
        if self.grant:
            self.channel.send("release", token=self.grant["token"])
            self.grant = self.target = None

    def grant_expired(self):
        return selection.reservation_expired(self.grant, selection.now())

    def reserve(self, source, key):
        try:
            now = selection.now()
            self.network_until = {name: end for name, end in self.network_until.items()
                                  if selection.timestamp(end) > now}
            choice, answer = decide(self.channel, self.job, source=source, key=key,
                                    exclude=self.skipped | self.network_until.keys(),
                                    redirect=None if key else self.redirect, refresh=bool(key and len(self.result["hops"]) > 1))
        except Rejected as exc:
            self.channel.event("reservation_failed", instance=source, reason=str(exc))
            self.set_alternatives({"why": exc.why, "why_reasons": getattr(exc, "why_reasons", None)})
            return exc.free_at
        self.grant = answer.get("reservation")
        if self.grant:
            self.target = choice
            self.set_alternatives(None)
            return None
        self.set_alternatives(answer)
        return earliest((answer.get("free_at"), None),
                        *((end, None) for end in self.network_until.values()))[0]

    def recipient(self, key, directory):
        grant = self.grant
        name, model = grant["instance"], grant["model"]
        job = dict(self.job, log=str(self.transfer.path(".log")), session=None)
        claim = dict(key=key, reservation=grant["token"], exclude=set(self.target.registry.instances) - {name})
        if self.grant_expired():
            raise Rejected("reservation expired before import")
        # Custom importers may write directly into account state, so check the
        # binding before invoking them as well as after potentially slow work.
        choice, _ = decide(self.channel, job, checking=True, **claim)
        if self.expired():
            raise TimeoutError()
        target = choice.candidates[name, model].inst
        target.update(_account=grant["account"], _call=job, _baseline=dict(self.transfer.base))
        sid, publication = self.transfer.restore(target, choice.registry.adapters[name], directory)
        if self.expired():
            raise TimeoutError()
        if self.grant_expired():
            raise Rejected("reservation expired during import")
        if sid:
            self.transfer.receiving(sid)
            job.update(message=self.transfer.message())
        else:
            job = self.transfer.clean(job)
        choice, answer = decide(self.channel, job, **claim)
        self.own(answer)
        if publication and not self.expired():
            self.transfer.publish(directory, choice.candidates[name, model].inst, publication)
        return Admission(choice, answer, job, sid, incoming=True)

    def claim(self, source, key):
        """Keep X's lease until the broker atomically swaps it for a freshly checked Y."""
        expired = set()
        while not self.expired():
            if not self.grant:
                available = self.reserve(source, key)
                if not self.grant:
                    self.earliest_wait(available)
                    return None
            name = self.grant["instance"]
            try:
                with TemporaryDirectory(dir=self.transfer.root) as directory:
                    admission = self.recipient(key, directory)
            except (OSError, ValueError, RuntimeError) as exc:
                reason = str(exc) if isinstance(exc, Rejected) else type(exc).__name__
                self.channel.event("target_lost", instance=name, reason=reason)
                if isinstance(exc, Rejected) and (exc.why or getattr(exc, "why_reasons", None)):
                    self.add_rejected(name, {"why": exc.why, "why_reasons": exc.why_reasons})
                self.earliest_wait(getattr(exc, "free_at", None))
                if self.active != key:
                    # Y was admitted but never started. Its incoming lease
                    # authorizes reselection with the untouched X packet.
                    source, key = name, self.active
                    self.skipped.add(name)
                    self.transfer.discard()
                    self.grant = self.target = None
                else:
                    if name in expired or not self.grant_expired():
                        self.skipped.add(name)
                    expired.add(name)
                    self.release()
                continue
            self.grant = self.target = None
            return admission
        return None

    def initial(self):
        job, session = self.job, self.session
        choice, answer = decide(self.channel, job, session=session)
        if answer["chosen"]:
            self.own(answer)
            return Admission(choice, answer, job, session.get("native") if session else None)
        self.wait_until = answer["free_at"]
        self.set_source(answer)
        if session and answer.get("reason") == "session_account_changed":
            self.result["reason"] = answer["reason"]
        elif session and job.get("model_tag") and session.get("filters") == selection.filters(job):
            self.redirect = answer.get("redirect")
            self.skipped.add(session["instance"])
            self.earliest_wait(self.reserve(session["instance"], None))
        if not self.grant:
            if choice.binding_error:
                raise Rejected(choice.binding_error)
            self.result.update(outcome="no_candidate", free_at=self.free_at())
            if self.wait_why():
                self.result["why"] = self.wait_why()
            return None
        self.transfer = Transfer(self.channel, job, session["baseline"], self.deadline, session)
        self.transfer.files = session.get("transfer") or {}
        if not self.transfer.files:
            pair = answer.get("readable")
            if pair:
                inst = choice.candidates[tuple(pair)].inst
                inst["_account"] = session.get("account")
                adapter = choice.registry.adapters[session["instance"]]
            else:
                inst, adapter = {"name": session["instance"]}, None
            self.transfer.capture(inst, adapter, session["native"], None, choice.registry.output_chars)
        item = self.claim(session["instance"], None)
        if not item:
            self.result.update(outcome="limited_wait", free_at=self.free_at())
            if self.wait_why():
                self.result["why"] = self.wait_why()
        return item

    def step(self, item):
        choice, answer = item.choice, item.answer
        key = answer["key"]
        name, model = answer["chosen"]
        inst = item.candidate.inst
        self.skipped.add(name)
        self.result.update(instance=name, type=inst["type"], model=model, stage="baseline")
        if not self.transfer:
            base = self.session["baseline"] if self.session else baseline(self.channel.api, Path(item.job["cwd"]))
            self.transfer = Transfer(self.channel, item.job, base, self.deadline, self.session)
            if self.session and self.session.get("transfer"):
                self.transfer.files = self.session["transfer"]
                item.job = (dict(item.job, message=self.transfer.message()) if item.native
                            else self.transfer.clean(item.job))
            elif self.session and self.session.get("interrupted") and self.transfer.archive.get("pending_note"):
                item.job = dict(item.job, message=self.transfer.message())
            elif self.session and not item.native:
                item.job = self.transfer.recover_input(item.job)
            elif self.session and self.session.get("interrupted") and not item.job.get("message"):
                item.job = dict(item.job, message="Continue the interrupted task from where you left off.")
        run = Supervisor(self, item)
        kind = run.run()
        if (self.network_until and run.confirmed and kind in ("limit", "network") and run.sid
                and self.transfer.progressed(inst, run.sid, choice.registry.output_chars)):
            self.network_until.clear()
        if kind == "network":
            # A CLI init alone cannot reset another instance's retry budget.
            self.network_until[name] = selection.retry_time(selection.now(), choice.registry.retry_seconds)
        if not model and kind == "network":
            self.result["reason"] = "network"
        if kind in ("done", "timeout") or not model or (kind == "other" and not self.grant):
            return None
        self.result["stage"] = "handoff"
        if not self.grant:
            self.earliest_wait(self.reserve(name, key))
        if run.confirmed and not self.expired():
            self.transfer.capture(inst, run.adapter, run.sid, run.note.written, choice.registry.output_chars)
            # If nobody can take over, checkpoint X without changing the next
            # ordinary resume on X into a recovery instruction.
            files = self.transfer.files if self.grant or self.transfer.files["note"] else None
            self.channel.send("transfer", key=key, files=files, archive=self.transfer.archive)
        if self.grant:
            next_item = self.claim(name, key)
            if next_item or self.expired():
                return next_item
        if kind == "network":
            if not self.wait_until:
                self.wait_until = selection.retry_time(selection.now(), choice.registry.retry_seconds)
            # Distinguish an exhausted network retry budget on every route
            # from a wait for a busy or quota-limited alternative.
            if all(agent in self.network_until for agent, _ in choice.registry.candidates(self.job)):
                self.result["reason"] = "network"
        self.result.update(outcome="limited_wait", free_at=self.free_at())
        if self.wait_why():
            self.result["why"] = self.wait_why()
        self.channel.event("handoff_wait", instance=name, reason=kind, free_at=self.result["free_at"])
        return None

    def run(self):
        try:
            item = self.initial()
            while item:
                try:
                    item = self.step(item)
                except (Exception, SystemExit) as exc:
                    result = self.result
                    result.update(code=result["code"] or 1, error=type(exc).__name__)
                    failure = item.candidate.inst.get("_failure")
                    if isinstance(failure, Failure):
                        result["reason"] = failure.value
                    elif isinstance(exc, FileNotFoundError):
                        result["reason"] = "required file or executable unavailable"
                    elif isinstance(exc, PermissionError):
                        result["reason"] = "permission denied"
                    else:
                        result["reason"] = f"agent {result['stage']} failed"
                    return
            if self.result["outcome"] != "done" and not self.result["code"]:
                self.result["code"] = 1
            self.result.pop("stage", None)
        except (TimeoutError, Rejected):
            if not self.expired():
                raise
        finally:
            if self.expired():
                self.result.update(code=process.TIMEOUT_CODE, outcome="failed", reason="call deadline exceeded")
                self.result.pop("free_at", None)
                self.result.pop("why", None)
                self.result.pop("reply", None)
            try:
                self.leases.close()
            finally:
                try:
                    self.release()
                finally:
                    if self.transfer:
                        self.transfer.discard()


def call(config, *, api=None):
    if api is None:
        return project_call(config)
    return invoke(config, api, api.unit.name)


def prepare(api, registry, job, previous, session=None, *, exclude=(), refresh=False, deadline=None, fits=None):
    pairs = [pair for pair in registry.candidates(job, session) if pair[0] not in exclude]
    names = dict.fromkeys(name for name, _ in pairs)
    binding_error = None
    for name in names:
        inst = registry.instances[name]
        if session and any(inst[k] != session[k] for k in ("type", "home", "host")):
            binding_error = "session instance changed type, home or host"
            pairs = []
            break
        if inst["host"] != "local":
            continue  # Keep the rejection in the decision without invoking the remote handler.
        if deadline is not None and "adapter" in inst:
            inst.update(_api=api, _call=job, _spawn=process.spawn, _deadline=deadline)
            continue  # The bounded probe must verify the handler before health.
        handler = adapters.session_binding(registry.adapters[name], inst)
        if session and handler != session.get("handler"):
            binding_error = "session handler changed or cannot be verified"
            pairs = []
            break
        inst.update(_api=api, _call=job, _spawn=process.spawn, _handler=handler, _deadline=deadline)
    if session and session.get("account") is not None and session["instance"] in names:
        refresh |= "adapter" in registry.instances[session["instance"]]
    interval = registry.poll_seconds
    if refresh:
        registry.poll_seconds = 0
    try:
        if deadline is not None:
            prepared = polling.bounded(api, registry, pairs, previous, session, deadline, fits=fits)
        elif previous is not None:
            prepared = polling.offline(api, registry, pairs, previous, session, fits=fits)
        else:
            prepared = polling.prepare(registry, pairs, None, session, fits=fits)
    finally:
        registry.poll_seconds = interval
    prepared.choice.binding_error = binding_error or prepared.binding_error
    return prepared


def ready_for(channel, job, reservation):
    """Whether one of the candidates checked so far could take this call, judged as the decision will judge it."""
    def fits(candidates):
        state = Machine(channel.api).snapshot()
        options = selection.choose(candidates, state, channel.info, selection.now(), reservation,
                                   selection.filters(job))[0]
        return any(not reservation or state["reservations"].get(name, {}).get("token") == reservation
                   for name, _ in options)
    return fits


def decide(channel, job, *, source=None, key=None, session=None, reservation=None, exclude=(), redirect=None,
           checking=False, refresh=False):
    """Retry preparation only after an explicit refusal to commit stale policy."""
    op = "handoff" if key and source else "reserve" if source else "admit"
    fits, stale_policy = ready_for(channel, job, reservation), 0
    while stale_policy < 3:
        if channel.deadline is not None and time.monotonic() >= channel.deadline:
            raise TimeoutError("call deadline exceeded")
        registry = Registry(channel.api)
        prepared = prepare(channel.api, registry, job, channel.snapshot(), session,
                           exclude=set(exclude) | ({source} if source else set()), refresh=bool(reservation) or refresh,
                           deadline=channel.deadline, fits=fits)
        answer = channel.decide(op, prepared, job, source=source, key=key, session=session, reservation=reservation,
                                redirect=redirect, checking=checking)
        if answer.get("retry"):
            stale_policy += 1
            channel.event("prepare_retry", reason="registry or broker changed")
        elif fits and prepared.skipped and not answer.get("chosen") and "why" in answer:
            fits = None  # The one which looked ready cannot take the call after all: wait for the slow ones.
        else:
            return prepared.choice, answer
    raise Rejected("registry changed repeatedly during admission")


def reserve(api, job, info, source):
    """Explicit reservation, e.g. for an already interrupted session."""
    return decide(Channel(api, info), job, source=source)[1]


def handoff(channel, job, key, source):
    """Check the live source and reserve a successor atomically before asking for a note."""
    return decide(channel, job, source=source, key=key)[1]


def invoke(config, api, caller, *, progress=None):
    api = api.of("agents")
    job = normalize(config, api.project.root)
    owner = {"project": str(api.project.common_dir), "task": job.get("task"),
             "unit": caller if job.get("task") is None else None}
    info = {**owner, "call": uuid.uuid4().hex, "session": job.get("session") or uuid.uuid4().hex}
    channel = Channel(api, info)
    if job.get("timeout"):
        channel.deadline = time.monotonic() + job["timeout"]
    job["log"] = job.get("log") or str(api.store("logs").path / (info["call"] + ".log"))
    result = {"code": 1, "instance": None, "type": None, "model": None, "session": job.get("session"),
              "log": job["log"], "outcome": "failed", "hops": [], "stage": "registry"}
    channel.event("call", config={k: v for k, v in job.items() if k not in ("message", "env")})
    try:
        result["stage"] = "session"
        session = channel.send("session")["session"] if job.get("session") else None
        Invocation(channel, job, session, result, progress).run()
        return result
    except (Exception, SystemExit) as exc:
        # Only known client rejections are safe to quote. Adapter messages can contain input.
        result["error"] = type(exc).__name__
        if isinstance(exc, Rejected):
            result["reason"] = str(exc)
        raise
    finally:
        channel.event("result", result={k: v for k, v in result.items() if k != "reply"})


def project_call(config):
    """Use the project's own client, set and environment when called without a unit API."""
    root = Path.cwd()
    for folder in (root, *root.parents):
        client = folder / "_echo/client/echo.py"
        if client.is_file():
            env = {k: v for k, v in os.environ.items() if k.upper() != "ECHO_OWNER"}
            env["PYTHONIOENCODING"] = "utf-8"
            proc = subprocess.run([sys.executable, str(client), "agents", "call", "--config", "-"],
                                  input=json.dumps(config), capture_output=True, encoding="utf-8", env=env)
            if not proc.stdout:
                raise ValueError(proc.stderr.strip() or "agents call returned no result")
            return json.loads(proc.stdout)
    raise ValueError("agents call needs a project or a unit API")


def worktree_changes(repo: str) -> set[str]:
    r = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=repo, capture_output=True,
                       text=True, encoding="utf-8")
    lines = {l for l in r.stdout.splitlines() if l.strip()}
    return {l for l in lines if not l[3:].strip('"').startswith(IGNORED_CHANGES)}


def batch(api, jobs: list[dict], parallel: int, check_clean: str | None = None) -> tuple[list[dict], list[str]]:
    """Run jobs in parallel. Returns the results and the working-tree changes the agents left in check_clean."""
    if not isinstance(jobs, list) or not all(isinstance(j, dict) for j in jobs):
        raise ValueError("agents batch expects a list of calls")
    configs = [normalize({k: v for k, v in job.items() if k != "id"}, api.project.root) for job in jobs]
    if configs:
        validate(api)
    before = worktree_changes(check_clean) if check_clean else set()

    def one(index):
        result = call(configs[index], api=api)
        return {**result, "id": jobs[index].get("id")}

    # A batch can occupy its own last eligible instance. Allow refused calls to
    # run after their peers release it. A known free_at may concern another
    # instance. Narrow to a serial pass without waiting for external quota
    # or retrying any job that started.
    width = max(1, parallel)
    pending = list(range(len(jobs)))
    results = [None] * len(jobs)
    while pending:
        with ThreadPoolExecutor(max_workers=width) as pool:
            for i, result in zip(pending, pool.map(one, pending)):
                results[i] = result
        if width == 1 or not any(results[i]["hops"] for i in pending):
            break
        pending = [i for i in pending if results[i]["outcome"] == "no_candidate"]
        width //= 2
    return results, sorted(worktree_changes(check_clean) - before) if check_clean else []


def validate(api):
    """Fail before detaching the runner, with the registry location and example."""
    try:
        Registry(api.of("agents"))
    except (ValueError, OSError) as exc:
        raise api.EchoError(str(exc)) from exc


def start(api, job, out):
    """Run the same CLI asynchronously. The job carries the chain build for its children."""
    argv = api.command("agents", "call", ["--config", "-", "--stream"])
    return process.spawn(process.guarded(argv, supervise_tree=True), api.project.root, out, api.env(), json.dumps(job))


def cancel(proc):
    """Stop the client including adapters which create new process groups."""
    if os.name == "nt":
        process.stop(proc)
    elif proc.poll() is None:
        proc.terminate()  # ask the guard to reap detached descendants too
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.stop_descendants(proc.pid)
            proc.wait()


def activity(api, task, session):
    """Resolve the current native transcript and pending tool call without exposing native ids."""
    if not session:
        return None, None
    try:
        owner = {"project": str(api.project.common_dir), "task": task, "unit": None}
        record = Machine(api.of("agents")).session(session, owner)
        adapter = adapters.BUILTINS.get(record["type"])
        if hasattr(adapter, "activity"):
            return None, adapter.activity(record, record["native"])
        if hasattr(adapter, "tool_events"):
            chat = adapters.common.transcript(adapter.PATTERN, record, record["native"])
            if chat:
                return str(chat), adapters.common.pending_since(chat, adapter.tool_events)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, Rejected):
        pass
    return None, None
