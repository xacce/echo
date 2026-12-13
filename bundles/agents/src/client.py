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

from . import adapters, process, selection
from .adapters.common import Failure
from .machine import Machine, Rejected, baseline, same_file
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


def probe(registry, names, previous):
    health, updates = {}, {}
    for name in names:
        inst, adapter = registry.instances[name], registry.adapters[name]
        health[name] = ""
        if inst["host"] != "local":
            health[name] = "remote host unavailable"
            continue
        if not inst["_call"]["tools"] and not getattr(adapter, "supports_no_tools", True):
            health[name] = f"{inst['type']} cannot disable all tools"
            continue
        old = previous.get(name)

        def due(inst=inst, old=old):
            return (not selection.matches(old, inst) or old.get("handoff_at") != inst["handoff_at"]
                    or selection.stale(old, selection.now(), registry.poll_seconds, inst))

        inst["_poll_due"] = due
        stage = "health"
        try:
            if not adapter.health(inst):
                health[name] = inst.get("_health_error", "CLI or account unavailable")
                continue
            if getattr(adapter, "modelless", False) or hasattr(adapter, "model_account"):
                continue
            stage = "limits"
            if due():
                updates[name] = selection.snapshot(adapter.limits(inst), selection.now(), inst)
            record = updates.get(name, old)
            if record:
                inst.setdefault("_account", record["account"])
                if (old and old.get("binding") == selection.binding(inst) and old.get("account") is not None
                        and record["account"] is None):
                    health[name] = "previous account could not be verified"
        except (Exception, SystemExit) as e:
            health[name] = f"{stage} failed ({type(e).__name__})"
    return health, updates


def execute(machine, key, info, choice, job, session, result):
    registry = choice.registry
    inst = choice.candidates[result["instance"], result["model"]].inst
    adapter = registry.adapters[result["instance"]]
    model = registry.models[result["model"]]["runs_on"][inst["type"]] if result["model"] else None
    log = job["log"]
    result["stage"] = "baseline"
    base = session["baseline"] if session else baseline(inst["_api"], Path(job["cwd"]))

    def event(name, **fields):
        with machine.store.lock():
            machine.event(name, **info, **fields)

    inst.update(_baseline=dict(base), _event=event)
    result["stage"] = "resume" if session else "start"
    Path(log).parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + job["timeout"] if job.get("timeout") else None
    child = None

    def started(proc):
        nonlocal child
        child = proc
        machine.started(key, proc)

    inst["_started"] = started
    machine.launching(key)
    try:
        if session:
            proc, sid = adapter.resume(inst, model, session["native"], job.get("message") or "")
        else:
            proc, sid = adapter.start(inst, model, job)
        if child is None:
            started(proc)
        with machine.store.lock():
            active = machine.read()["active"][key]
            machine.event("start", **info, instance=inst["name"], native=sid, log=log, account=active["account"])
            if sid and not session:
                machine.save_session(info, inst, sid, base)
        result["hops"].append(inst["name"])
        result["stage"] = "wait"
        try:
            code = process.wait(proc, deadline)
        except subprocess.TimeoutExpired:
            process.stop(proc)
            code = process.TIMEOUT_CODE
    finally:
        if child is not None and child.poll() is None:
            process.stop(child)
        if inst.get("_attachment"):
            inst["_attachment"].unlink(missing_ok=True)
    result["code"] = code
    result["stage"] = "session"
    sid = sid or (session and session["native"])
    if not sid and hasattr(adapter, "session_id"):
        sid = adapter.session_id(inst, log)
    with machine.store.lock():
        machine.event("exit", **info, instance=inst["name"], code=code, native=sid)
        if sid:
            machine.save_session(info, inst, sid, base)
            result["session"] = info["session"]

    result["stage"] = "classify"
    classification = adapter.classify(inst, log, code)
    if isinstance(classification, str):
        classification = {"kind": classification}
    kind = classification["kind"]
    if kind not in ("other", "network", "limit"):
        raise ValueError("invalid adapter classification")
    observed = adapter.observed_limits(inst, log) if hasattr(adapter, "observed_limits") else None
    if kind == "limit":
        observed = {**(observed or {}), "remaining": 0, "source": "exit",
                    "resets_at": (observed or {}).get("resets_at") or classification.get("resets_at")}
    success = code == 0 and kind == "other" and not classification.get("failed")
    if classification.get("failed"):
        result["reason"] = "CLI reported failure or an incomplete result"
    free = machine.finish(key, info, choice, kind, observed, success=success)
    if kind == "limit":
        result.update(outcome="limited_wait", free_at=free)
    elif success:
        if not job["tools"]:
            result["stage"] = "reply"
            result["reply"] = adapter.reply(inst, log)
        result["outcome"] = "done"
    if result["outcome"] != "done" and code == 0:
        result["code"] = 1
    del result["stage"]


def call(config, *, api=None):
    if api is None:
        return project_call(config)
    return invoke(config, api, api.unit.name)


def invoke(config, api, caller):
    api = api.of("agents")
    job = normalize(config, api.project.root)
    machine = Machine(api)
    owner = {"project": str(api.project.common_dir), "task": job.get("task"),
             "unit": caller if job.get("task") is None else None}
    info = {**owner, "call": uuid.uuid4().hex, "session": job.get("session") or uuid.uuid4().hex}
    job["log"] = job.get("log") or str(machine.store.path / "logs" / (info["call"] + ".log"))
    machine.check_log(job["log"])
    result = {"code": 1, "instance": None, "type": None, "model": None, "session": job.get("session"),
              "log": job["log"], "outcome": "failed", "hops": [], "stage": "registry"}
    with machine.store.lock():
        machine.event("call", **info, config={k: v for k, v in job.items() if k not in ("message", "env")})
    try:
        registry = Registry(api)
        result["stage"] = "session"
        with machine.store.lock():
            session = machine.session(job.get("session"), owner)
            previous = machine.read()
        pairs = list(registry.candidates(job, session))
        names = dict.fromkeys(name for name, _ in pairs)
        for name in names:
            inst = registry.instances[name]
            if session and any(inst[k] != session[k] for k in ("type", "home")):
                raise Rejected("session instance changed type or home")
            handler = adapters.session_binding(registry.adapters[name], inst)
            if session and handler != session.get("handler"):
                raise Rejected("session handler changed or cannot be verified")
            inst.update(_api=api, _call=job, _spawn=process.spawn, _handler=handler)
        health, updates = probe(registry, names, previous["limits"])
        result["stage"] = "admission"
        choice = selection.Selection(registry, pairs, health, session)
        choice.poll_providers(previous, updates)
        with machine.admission(choice, previous, updates, info, job) as (chosen, free, key):
            if not chosen:
                result.update(outcome="no_candidate", free_at=free)
                del result["stage"]
            else:
                name, model = chosen
                result.update(instance=name, type=registry.instances[name]["type"], model=model)
                try:
                    execute(machine, key, info, choice, job, session, result)
                except (Exception, SystemExit) as e:
                    result.update(code=result["code"] or 1, error=type(e).__name__)
                    failure = choice.candidates[chosen].inst.get("_failure")
                    if isinstance(failure, Failure):
                        result["reason"] = failure.value
                    elif isinstance(e, FileNotFoundError):
                        result["reason"] = "required file or executable unavailable"
                    elif isinstance(e, PermissionError):
                        result["reason"] = "permission denied"
                    else:
                        result["reason"] = f"agent {result['stage']} failed"
        return result
    except (Exception, SystemExit) as exc:
        # Only known client rejections are safe to quote. Adapter messages can contain input.
        result["error"] = type(exc).__name__
        if isinstance(exc, Rejected):
            result["reason"] = str(exc)
        raise
    finally:
        with machine.store.lock():
            machine.event("result", **info, result={k: v for k, v in result.items() if k != "reply"})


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
