"""One local invocation. Units use call(config, api=api), or call(config) from a project.

In ECHO_HOME/settings.json, set agents.instances to a map of names to entries such as
{"type": "claude", "home": "~/.claude", "tags": ["work"]}. Optional agents.models replaces
the default map in unit.json. Instance home is the CLI configuration directory for Claude
and Codex, the XDG data root for OpenCode. A script uses command="<unit> <command> [args]".

agents call --config FILE takes e.g. {"agent_tags":["work"], "model_tag":"high",
"prompt_file":"job.md", "tools":false}. Omit model_tag for a modelless adapter.
The result names the registry model. Pass session back with the same project and task
and a new message to continue. With no available instance, free_at is the earliest
known release in UTC, or null. Unknown quota ranks after known quota at equal model
priority. The CLI exit code is the result's code.

Claude supports tools=false. Codex exec and OpenCode run cannot guarantee this mode,
so these pairs are rejected. OpenCode uses one active connection of the model's provider.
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
from pathlib import Path

from . import adapters, process, polling, selection
from .supervision import Supervisor
from .transfer import Transfer
from .adapters.common import Failure
from .machine import Machine, Rejected, baseline, same_file
from .channel import Channel
from .registry import Registry, tags


def normalize(config, root):
    if not isinstance(config, dict):
        raise ValueError("call: expected a JSON object")
    allowed = {"agent_tags", "model_tag", "prompt_file", "message", "cwd", "log", "tools",
               "job", "env", "timeout", "session", "task", "build"}
    unknown = config.keys() - allowed
    if unknown:
        raise ValueError(f"call: unknown fields {', '.join(sorted(unknown))}")
    job = {"tools": True, "message": "", "env": {}, "agent_tags": [], **config}
    tags(job["agent_tags"], "agent_tags")
    for key in ("model_tag", "session", "message"):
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


class Invocation:
    """One echo call. Every change of instance goes through the broker's selection policy."""
    def __init__(self, channel, job, session, result):
        self.channel, self.job, self.session, self.result = channel, job, session, result
        self.skipped = set()
        self.redirect = None
        self.grant = self.target = self.deadline = None
        self.transfer = None
        self.wait_until = None

    def expired(self):
        return self.deadline is not None and time.monotonic() >= self.deadline

    def release(self):
        if self.grant:
            self.channel.send("release", token=self.grant["token"])
            self.grant = self.target = None

    def grant_expired(self):
        return (selection.timestamp(self.grant["expires_at"]) <= selection.now()
                or time.monotonic() >= self.grant_deadline)

    def reserve(self, source, key):
        try:
            choice, answer = decide(self.channel, self.job, source=source, key=key, exclude=self.skipped,
                                    redirect=None if key else self.redirect)
        except Rejected as exc:
            self.channel.event("reservation_failed", instance=source, reason=str(exc))
            return None
        self.grant = answer.get("reservation")
        if self.grant:
            self.target = choice
            self.grant_deadline = time.monotonic() + choice.registry.reserve_seconds
        return answer.get("free_at")

    def claim(self, source, key, free):
        """Keep X's lease until the broker atomically swaps it for a freshly checked Y."""
        expired = set()
        while not self.expired():
            if not self.grant:
                available = self.reserve(source, key)
                if not self.grant:
                    return None, available or self.wait_until or free
            grant = self.grant
            name, model = grant["instance"], grant["model"]
            if self.grant_expired():
                self.channel.event("target_lost", instance=name, reason="reservation expired before import")
                if name in expired:
                    self.skipped.add(name)
                expired.add(name)
                self.release()
                continue
            target = self.target.candidates[name, model].inst
            target.setdefault("_account", grant["account"])
            job = dict(self.job, log=str(self.transfer.path(".log")), session=None)
            target.update(_call=job, _event=self.channel.event, _baseline=dict(self.transfer.base))
            sid = self.transfer.restore(target, self.target.registry.adapters[name])
            if sid:
                job.update(message=self.transfer.message())
            else:
                job = self.transfer.clean(job)
            if self.expired():
                break
            try:
                if self.grant_expired():
                    raise Rejected("reservation expired during import")
                choice, answer = decide(self.channel, job, key=key, reservation=grant["token"],
                                        exclude=set(self.target.registry.instances) - {name})
            except Rejected as exc:
                self.channel.event("target_lost", instance=name, reason=str(exc))
                if name in expired or not self.grant_expired():
                    self.skipped.add(name)
                expired.add(name)
                self.release()
                continue
            self.grant = self.target = None
            return (choice, answer, job, sid, True), free
        self.result["code"] = process.TIMEOUT_CODE
        return None, free

    def initial(self):
        job, session = self.job, self.session
        choice, answer = decide(self.channel, job, session=session)
        if not answer["chosen"]:
            if (session and job.get("model_tag") and session.get("filters") == selection.filters(job)):
                self.wait_until = answer["free_at"]
                self.redirect = answer.get("redirect")
                self.skipped.add(session["instance"])
                self.reserve(session["instance"], None)
            if not self.grant:
                self.result.update(outcome="no_candidate", free_at=answer["free_at"])
                return None
            self.transfer = Transfer(self.channel, job, session["baseline"])
            self.transfer.files = session.get("transfer") or {}
            if not self.transfer.files:
                candidate = next((c for c in choice.candidates.values()
                                  if c.inst.get("_account") == session.get("account")), None)
                inst = candidate.inst if candidate else {"name": session["instance"]}
                adapter = choice.registry.adapters.get(session["instance"]) if candidate else None
                self.transfer.capture(inst, adapter, session["native"], None, choice.registry.output_chars)
            item, free = self.claim(session["instance"], None, answer["free_at"])
            if not item:
                self.result.update(outcome="limited_wait", free_at=free)
            return item
        return choice, answer, job, session.get("native") if session else None, False

    def step(self, item):
        choice, answer, job, sid, incoming = item
        key = answer["key"]
        name, model = answer["chosen"]
        inst = choice.candidates[name, model].inst
        self.skipped.add(name)
        self.result.update(instance=name, type=inst["type"], model=model, stage="baseline")
        if not self.transfer:
            base = self.session["baseline"] if self.session else baseline(self.channel.api, Path(job["cwd"]))
            self.transfer = Transfer(self.channel, job, base)
            if self.session and self.session.get("transfer"):
                self.transfer.files = self.session["transfer"]
                job = dict(job, message=self.transfer.message()) if sid else self.transfer.clean(job)
            elif self.session and not sid:
                job = self.transfer.recover_input(job)
            elif self.session and self.session.get("interrupted") and not job.get("message"):
                job = dict(job, message="Continue the interrupted task from where you left off.")
        run = Supervisor(self, choice, answer, job, sid, incoming)
        kind, free = run.run()
        if kind == "done" or kind == "timeout" or not model:
            return None
        if kind == "other" and not self.grant:
            return None
        self.result["stage"] = "handoff"
        if not self.grant:
            available = self.reserve(name, key)
            if not free:
                free = available
        if self.grant:
            if run.confirmed:
                self.transfer.capture(inst, run.adapter, run.sid, run.note, choice.registry.output_chars)
                self.channel.send("transfer", key=key, files=self.transfer.files)
            next_item, free = self.claim(name, key, free)
            if next_item or self.expired():
                return next_item
        if kind != "network":
            free = free or self.wait_until
            self.result.update(outcome="limited_wait", free_at=free)
        self.channel.event("handoff_wait", instance=name, reason=kind, free_at=free)
        return None

    def run(self):
        try:
            item = self.initial()
            if self.job.get("timeout"):
                self.deadline = time.monotonic() + self.job["timeout"]
            while item:
                choice, answer, *_ = item
                with self.channel.lease(answer["key"]):
                    try:
                        item = self.step(item)
                    except (Exception, SystemExit) as exc:
                        result = self.result
                        result.update(code=result["code"] or 1, error=type(exc).__name__)
                        failure = choice.candidates[tuple(answer["chosen"])].inst.get("_failure")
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
        finally:
            self.release()


def call(config, *, api=None):
    if api is None:
        return project_call(config)
    return invoke(config, api, api.unit.name)


def prepare(api, registry, job, previous, session=None, *, exclude=(), refresh=False):
    pairs = [pair for pair in registry.candidates(job, session) if pair[0] not in exclude]
    names = dict.fromkeys(name for name, _ in pairs)
    for name in names:
        inst = registry.instances[name]
        if session and any(inst[k] != session[k] for k in ("type", "home")):
            raise Rejected("session instance changed type or home")
        handler = adapters.session_binding(registry.adapters[name], inst)
        if session and handler != session.get("handler"):
            raise Rejected("session handler changed or cannot be verified")
        inst.update(_api=api, _call=job, _spawn=process.spawn, _handler=handler)
    if previous is not None:
        if refresh:
            # A reservation holds capacity, not quota. Measure again after the transfer.
            interval = registry.poll_seconds
            registry.poll_seconds = 0
            try:
                return polling.offline(api, registry, pairs, previous, session)
            finally:
                registry.poll_seconds = interval
        return polling.offline(api, registry, pairs, previous, session)
    return polling.prepare(registry, pairs, None, session)


def decide(channel, job, *, source=None, key=None, session=None, reservation=None, exclude=(), redirect=None):
    """Retry preparation only after an explicit refusal to commit stale policy."""
    op = "handoff" if key and source else "reserve" if source else "admit"
    for _ in range(3):
        registry = Registry(channel.api)
        prepared = prepare(channel.api, registry, job, channel.snapshot(), session,
                           exclude=set(exclude) | ({source} if source else set()), refresh=bool(reservation))
        answer = channel.decide(op, prepared, job, source=source, key=key, session=session, reservation=reservation,
                                redirect=redirect)
        if not answer.get("retry"):
            return prepared.choice, answer
        channel.event("prepare_retry", reason="registry or broker changed")
    raise Rejected("registry changed repeatedly during admission")


def reserve(api, job, info, source):
    """Explicit reservation, e.g. for an already interrupted session."""
    return decide(Channel(api, info), job, source=source)[1]


def handoff(channel, job, key, source):
    """Check the live source and reserve a successor atomically before asking for a note."""
    return decide(channel, job, source=source, key=key)[1]


def invoke(config, api, caller):
    api = api.of("agents")
    job = normalize(config, api.project.root)
    owner = {"project": str(api.project.common_dir), "task": job.get("task"),
             "unit": caller if job.get("task") is None else None}
    info = {**owner, "call": uuid.uuid4().hex, "session": job.get("session") or uuid.uuid4().hex}
    channel = Channel(api, info)
    job["log"] = job.get("log") or str(api.store("logs").path / (info["call"] + ".log"))
    result = {"code": 1, "instance": None, "type": None, "model": None, "session": job.get("session"),
              "log": job["log"], "outcome": "failed", "hops": [], "stage": "registry"}
    channel.event("call", config={k: v for k, v in job.items() if k not in ("message", "env")})
    try:
        result["stage"] = "session"
        session = channel.send("session")["session"] if job.get("session") else None
        Invocation(channel, job, session, result).run()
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
