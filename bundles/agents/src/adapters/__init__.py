"""Adapter contract. Modules take an instance dict, model binding (or None) and call dict.

start and resume return (Popen, native session id). The adapter writes both streams to call["log"].
On resume the original call options are available as inst["_call"]. inst["_api"] is the agents API.
Optional session_binding(inst) returns stable JSON describing the handler beyond type, home, account
and adapter path. It runs before health or launch, without call data. During start and resume,
inst["_baseline"] is the original Git snapshot. inst["_event"](name, **fields) journals safe metadata
for the current call. Never include prompt content, environment values or raw exceptions.
Adapters doing work after spawning should call inst["_started"](proc) immediately after Popen.
The client registers the returned process otherwise. Use inst["_spawn"](argv, cwd, out, env, stdin,
inst["_started"]) to track the whole tree even if a wrapper exits first. A custom Popen must stay
alive for its children or use a separate POSIX process group.
health returns bool, limits returns None or {remaining, resets_at, source, account?}, classify returns
{kind: limit|network|other, resets_at?}. Times are ISO in UTC.
export(inst, session) returns a path to visible JSONL turns (user, assistant, tool_call, tool_result, note).
The client supplies a temporary _history_dir and an _output_chars limit for each tool result.
Optional import_(inst, path) and same-type migrate(source, target, session) return a native id.
notify(inst, session, text) delivers one live instruction. Return False if unavailable.
safe_point, notify, export, import_ and migrate run in bounded child processes. They receive
JSON call data and fresh _api and _spawn helpers. Importers can use history.stage with _stage_dir
to defer publication in the target home until admission. The adapter owns any direct writes.
With a call deadline, custom binding, launch and inspection also run in supervised processes.
A note-only resume always runs under supervision, even without a call deadline. Do not rely
on module globals or instance mutations to communicate between hooks. Return a native session
id and write evidence to the log or transcript. Optional opened(inst, session, log) must confirm
this exact session from CLI evidence, even on failure. Without it, a matching native id plus a
new visible action in export or successful completion confirms the transfer.
Optional final_event(inst, log) returns whether the CLI has written its terminal result event.
The supervisor then gives the process 60 seconds to exit before stopping it and keeping the answer.
"""
import hashlib
import importlib.util
import inspect
import json
import os
from pathlib import Path

from . import claude, codex, opencode, script

BUILTINS = {"claude": claude, "codex": codex, "opencode": opencode, "script": script}
EXAMPLE = {"agents": {"instances": {"work": {"type": "claude", "home": "~/.claude", "tags": ["local"]}},
                      "models": {"opus": {"tags": ["high"], "runs_on": {"claude": {"model": "claude-opus-5-5"}}}}}}
REQUIRED = {"health": 1, "limits": 1, "start": 3, "resume": 4, "classify": 3,
            "export": 2, "safe_point": 2, "spend": 4, "reply": 2}


def session_binding(adapter, inst):
    """Fingerprint the handler without persisting command arguments or custom settings."""
    parts = {}
    if "adapter" in inst:
        parts["path"] = os.path.normcase(inst["adapter"])
    if hasattr(adapter, "session_binding"):
        parts["handler"] = adapter.session_binding(inst)
    if not parts:
        return None
    data = json.dumps(parts, sort_keys=True, allow_nan=False).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def load(inst):
    kind = inst["type"]
    if kind in BUILTINS:
        if "adapter" in inst:
            raise ValueError(f"adapter is only for custom types, got {kind!r}")
        module = BUILTINS[kind]
    else:
        if "adapter" not in inst:
            raise ValueError(f"unknown type {kind!r}, supply an adapter path")
        path = Path(inst["adapter"]).expanduser()
        if not path.is_absolute() or path.suffix != ".py":
            raise ValueError("adapter must be an absolute path to a Python file")
        path = path.resolve()
        inst["adapter"] = str(path)
        spec = importlib.util.spec_from_file_location("echo_agent_adapter", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    signatures = dict(REQUIRED)
    for hook, count in {"session_binding": 1, "import_": 2, "migrate": 3, "notify": 3, "opened": 3,
                        "final_event": 2}.items():
        if hasattr(module, hook):
            signatures[hook] = count
    for name, arity in signatures.items():
        try:
            inspect.signature(getattr(module, name)).bind(*([None] * arity))
        except (AttributeError, ValueError, TypeError) as e:
            raise ValueError(f"adapter requires {name} with {arity} arguments") from e
    if module is script and len(inst.get("command", "").split()) < 2:
        raise ValueError("command must be '<unit> <command> [arg ...]'")
    return module
