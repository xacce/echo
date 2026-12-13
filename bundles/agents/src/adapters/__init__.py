"""Adapter contract. Modules take an instance dict, model binding (or None) and call dict.

start and resume return (Popen, native session id). The adapter writes both streams to call["log"].
On resume the original call options are available as inst["_call"]. inst["_api"] is the agents API.
Adapters doing work after spawning should call inst["_started"](proc) immediately after Popen.
The client registers the returned process otherwise. Use inst["_spawn"](argv, cwd, out, env, stdin,
inst["_started"]) to track the whole tree even if a wrapper exits first. A custom Popen must stay
alive for its children or use a separate POSIX process group.
health returns bool, limits returns None or {remaining, resets_at, source, account?}, classify returns
{kind: limit|network|other, resets_at?}. Times are ISO in UTC. Optional hooks: import_, migrate, notify.
"""
import importlib.util
import inspect
from pathlib import Path

from . import claude, codex, opencode, script

BUILTINS = {"claude": claude, "codex": codex, "opencode": opencode, "script": script}
EXAMPLE = {"agents": {"instances": {"work": {"type": "claude", "home": "~/.claude", "tags": ["local"]}}}}
REQUIRED = {"health": 1, "limits": 1, "start": 3, "resume": 4, "classify": 3,
            "export": 2, "safe_point": 2, "spend": 4, "reply": 2}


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
        spec = importlib.util.spec_from_file_location("echo_agent_adapter", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    for name, arity in REQUIRED.items():
        try:
            inspect.signature(getattr(module, name)).bind(*([None] * arity))
        except (AttributeError, ValueError, TypeError) as e:
            raise ValueError(f"adapter requires {name} with {arity} arguments") from e
    if module is script and len(inst.get("command", "").split()) < 2:
        raise ValueError("command must be '<unit> <command> [arg ...]'")
    return module
