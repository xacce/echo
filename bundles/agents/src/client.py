"""One local invocation. Units use call(config, api=api), or call(config) from a project.

In ECHO_HOME/settings.json, set agents.instances to a map of names to entries such as
{"type": "claude", "home": "~/.claude", "tags": ["work"]}. Optional agents.models replaces
the default map in unit.json. Instance home is the CLI configuration directory for Claude
and Codex, the XDG data root for OpenCode. A script uses command="<unit> <command> [args]".

agents call --config FILE takes e.g. {"agent_tags":["work"], "model_tag":"high",
"prompt_file":"job.md", "tools":false}. Omit model_tag for a modelless adapter.
Tool jobs return the reply on success. A recorded session includes spend when available.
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
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from . import adapters, process, polling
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
               "job", "env", "timeout", "session", "task", "build", "ttl"}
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


def execute(channel, key, choice, job, session, result, progress=None):
    registry = choice.registry
    inst = choice.candidates[result["instance"], result["model"]].inst
    adapter = registry.adapters[result["instance"]]
    model = registry.models[result["model"]]["runs_on"][inst["type"]] if result["model"] else None
    log = job["log"]
    result["stage"] = "baseline"
    base = session["baseline"] if session else baseline(inst["_api"], Path(job["cwd"]))

    inst.update(_baseline=dict(base), _event=channel.event)
    result["stage"] = "resume" if session else "start"
    Path(log).parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + job["timeout"] if job.get("timeout") else None
    child = None
    began = datetime.now(timezone.utc).isoformat()

    def started(proc):
        nonlocal child
        child = proc
        channel.send("started", key=key, pid=proc.pid, birth=process.birth(proc.pid), pgid=process.group(proc))

    inst["_started"] = started
    channel.send("launching", key=key)
    try:
        if session:
            proc, sid = adapter.resume(inst, model, session["native"], job.get("message") or "")
        else:
            proc, sid = adapter.start(inst, model, job)
        if child is None:
            started(proc)
        channel.send("start", key=key, native=sid, baseline=base)
        result["hops"].append(inst["name"])
        if progress:
            progress({"instance": inst["name"], "model": result["model"],
                      "session": channel.info["session"] if sid else None, "log": log})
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
    channel.send("exit", key=key, code=code, native=sid, baseline=base)
    if sid:
        result["session"] = channel.info["session"]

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
    free = channel.send("finish", key=key, kind=kind, observed=observed, success=success)["free_at"]
    if sid:
        try:
            result["spend"] = adapter.spend(inst, sid, began, datetime.now(timezone.utc).isoformat())
        except Exception as exc:
            result["spend"] = {"error": type(exc).__name__}
    if kind == "network":
        result["reason"] = "network"
    if kind == "limit":
        result.update(outcome="limited_wait", free_at=free)
    elif success:
        if job["job"] == "tool":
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


def prepare(api, registry, job, previous, session=None, *, exclude=()):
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
        return polling.offline(api, registry, pairs, previous, session)
    return polling.prepare(registry, pairs, None, session)


def decide(channel, job, *, source=None, key=None, session=None, reservation=None):
    """Retry preparation only after an explicit refusal to commit stale policy."""
    op = "handoff" if key else "reserve" if source else "admit"
    for _ in range(3):
        registry = Registry(channel.api)
        prepared = prepare(channel.api, registry, job, channel.snapshot(), session,
                           exclude={source} if op == "reserve" else ())
        answer = channel.decide(op, prepared, job, source=source, key=key, session=session, reservation=reservation)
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


def invoke(config, api, caller, *, progress=None):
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
        choice, answer = decide(channel, job, session=session)
        if not answer["chosen"]:
            result.update(outcome="no_candidate", free_at=answer["free_at"])
            del result["stage"]
        else:
            chosen = tuple(answer["chosen"])
            name, model = chosen
            inst = choice.candidates[chosen].inst
            inst.setdefault("_account", answer["account"])
            result.update(instance=name, type=inst["type"], model=model)
            with channel.lease(answer["key"]):
                try:
                    execute(channel, answer["key"], choice, job, session, result, progress)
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
