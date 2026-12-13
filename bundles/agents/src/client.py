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

from . import run, selection
from .machine import Machine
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
    job["job"] = run.job_kind(job)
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
    if job.get("log") and job["log"] == job.get("prompt_file"):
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
        try:
            if not adapter.health(inst):
                health[name] = "CLI or account unavailable"
                continue
            if getattr(adapter, "modelless", False):
                continue
            if selection.stale(previous.get(name), selection.now(), registry.poll_seconds):
                updates[name] = selection.snapshot(adapter.limits(inst), selection.now())
        except (Exception, SystemExit) as e:
            health[name] = f"probe failed ({type(e).__name__})"
    return health, updates


def stop(process):
    # A user adapter may return a Popen in the client's own process group.
    if os.name != "nt" and process.poll() is None and os.getpgid(process.pid) != process.pid:
        process.kill()
        process.wait()
    else:
        run.kill(process)


def execute(machine, inst, adapter, model, job, native, info, result):
    log = job["log"]
    Path(log).parent.mkdir(parents=True, exist_ok=True)
    inst["_call"] = job
    deadline = time.monotonic() + job["timeout"] if job.get("timeout") else None
    if native:
        process, sid = adapter.resume(inst, model, native, job.get("message") or "")
    else:
        process, sid = adapter.start(inst, model, job)
    try:
        with machine.store.lock():
            machine.event("start", **info, instance=inst["name"], native=sid, log=log)
        result["hops"].append(inst["name"])
        try:
            code = process.wait(timeout=max(0, deadline - time.monotonic()) if deadline else None)
        except subprocess.TimeoutExpired:
            stop(process)
            code = run.TIMEOUT_CODE
    finally:
        if process.poll() is None:
            stop(process)
    result["code"] = code
    sid = sid or native
    if not sid and hasattr(adapter, "session_id"):
        sid = adapter.session_id(inst, log)
    with machine.store.lock():
        machine.event("exit", **info, instance=inst["name"], code=code, native=sid)
        if sid:
            machine.store.write(f"sessions/{info['session']}.json", json.dumps({
                **info, "instance": inst["name"], "type": inst["type"], "home": inst["home"], "native": sid}))
            result["session"] = info["session"]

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
    with machine.store.lock():
        if observed and observed.get("remaining") is not None:
            state = machine.read()
            current = state["limits"].get(inst["name"], {})
            record = selection.snapshot(observed, selection.now())
            if record["account"] is None:
                record["account"] = current.get("account")
            if (not current.get("resets_at") or selection.timestamp(current["resets_at"]) <= selection.now()
                    or (record["resets_at"] or "") > current["resets_at"]):
                state["limits"][inst["name"]] = record
                machine.save(state)
            if kind == "limit":
                result["free_at"] = state["limits"][inst["name"]]["resets_at"]
        machine.event("classification", **info, kind=kind, resets_at=result.get("free_at"))
    if kind == "limit":
        result["outcome"] = "limited_wait"
    elif code == 0 and kind == "other":
        if not job["tools"]:
            result["reply"] = adapter.reply(inst, log)
        result["outcome"] = "done"
    if result["outcome"] != "done" and code == 0:
        result["code"] = 1


def call(config, *, api=None):
    if api is None:
        return project_call(config)
    api = api.of("agents")
    job = normalize(config, api.project.root)
    registry = Registry(api)
    machine = Machine(api)
    owner = {"project": str(api.project.common_dir), "task": job.get("task")}
    info = {**owner, "call": uuid.uuid4().hex, "session": job.get("session") or uuid.uuid4().hex}
    job["log"] = job.get("log") or str(machine.store.path / "logs" / (info["call"] + ".log"))
    with machine.store.lock():
        machine.event("call", **info, config={k: v for k, v in job.items() if k not in ("message", "env")})
        session = machine.session(job.get("session"), owner)
        previous = machine.read()["limits"]
    pairs = list(registry.candidates(job, session))
    names = dict.fromkeys(name for name, _ in pairs)
    for name in names:
        inst = registry.instances[name]
        if session and any(inst[k] != session[k] for k in ("type", "home")):
            raise ValueError("session instance changed type or home")
        inst["_api"] = api
    health, updates = probe(registry, names, previous)
    result = {"code": 1, "instance": None, "type": None, "model": None, "session": job.get("session"),
              "log": job["log"], "outcome": "failed", "hops": []}
    with machine.admission(registry, pairs, health, previous, updates, info) as (chosen, free):
        if not chosen:
            result.update(outcome="no_candidate", free_at=free)
        else:
            name, key = chosen
            inst = registry.instances[name]
            model = registry.models[key]["runs_on"][inst["type"]] if key else None
            result.update(instance=name, type=inst["type"], model=key)
            try:
                execute(machine, inst, registry.adapters[name], model, job,
                        session["native"] if session else None, info, result)
            except (Exception, SystemExit) as e:
                result.update(code=result["code"] or 1, error=type(e).__name__)
        with machine.store.lock():
            machine.event("result", **info, result={k: v for k, v in result.items() if k != "reply"})
    return result


def project_call(config):
    """Use the project's own client, set and environment when called without a unit API."""
    root = Path.cwd()
    for folder in (root, *root.parents):
        client = folder / "_echo/client/echo.py"
        if client.is_file():
            proc = subprocess.run([sys.executable, str(client), "agents", "call", "--config", "-"],
                                  input=json.dumps(config), capture_output=True, encoding="utf-8",
                                  env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            if not proc.stdout:
                raise ValueError(proc.stderr.strip() or "agents call returned no result")
            return json.loads(proc.stdout)
    raise ValueError("agents call needs a project or a unit API")
