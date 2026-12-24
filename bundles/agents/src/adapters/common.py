"""Process and transcript helpers shared only by the built-in adapters."""
import json
import os
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

from .. import history, process, selection
from . import tools
from ..session import INDEX_ENV, JOB_ENV, context

# How long one CLI command of an availability check may take. A healthy CLI can be slow:
# `opencode auth list` and `opencode models` each take about 12 s on Windows.
CLI_SECONDS = 30


class Failure(Enum):
    WORKTREE = "unit command requires a worktree of the calling clone"
    COMMAND = "could not prepare unit command on the requested build"


def resume_with(start):
    def resume(inst, model, session, message):
        return start(inst, model, dict(inst["_call"], message=message), session)
    return resume


def environment(inst, overrides, *, protected=(), prefixes=(), provider_keys=False):
    """Build once per instance. Probes and inference see the same home and login sources."""
    if "_env" in inst:
        return inst["_env"]
    call = inst.get("_call", {})
    api = inst.get("_api")
    base = api.env(call.get("build")) if api else os.environ
    frozen = {"HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PATH", "ECHO_HOME", "ECHO_BUILD",
              "ECHO_OWNER", "PYTHONPATH", "XDG_DATA_HOME", "XDG_CONFIG_HOME"}
    additions = {k: v for k, v in call.get("env", {}).items() if k.upper() not in frozen}

    def keep(key):
        name = key.upper()
        if name in protected or name.startswith(prefixes) or name in (INDEX_ENV, "CLAUDE_PROJECT_DIR", "ECHO_OWNER"):
            return False
        return not (provider_keys and name.endswith(("_API_KEY", "_ACCESS_KEY", "_AUTH_TOKEN", "_API_TOKEN")))

    child = {k: v for k, v in {**base, **additions}.items() if keep(k)}
    child.update(overrides)
    child[JOB_ENV] = call.get("job", "tool")
    inst["_env"] = child
    return child


def budget(inst, maximum):
    deadline = inst.get("_deadline")
    return maximum if deadline is None else min(maximum, max(0, deadline - time.monotonic()))


def stop_late(inst, proc, seconds, finished):
    """Stop the CLI's whole tree once its time is up or the check is given up, unless it finished first."""
    cancel = inst.get("_cancel")
    end = time.monotonic() + budget(inst, seconds)
    while not finished():
        left = end - time.monotonic()
        if left <= 0 or (cancel and cancel.is_set()):
            process.end(proc)
            return True
        time.sleep(min(.05, left))
    return False


def probe(inst, env, *args):
    exe = tools.find_exe(inst["type"])
    if not exe:
        return None
    # A file, not a pipe: a shim's descendant which keeps the output open cannot hold us past the limit.
    with tempfile.TemporaryFile() as output:
        with subprocess.Popen(process.contained_argv([exe, *args]), env=env, cwd=inst.get("_call", {}).get("cwd"),
                              stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL) as proc:
            if stop_late(inst, proc, CLI_SECONDS, lambda: proc.poll() is not None):
                raise subprocess.TimeoutExpired(proc.args, CLI_SECONDS)
        if proc.returncode:
            return None
        output.seek(0)
        return output.read().decode("utf-8", "replace").replace("\r\n", "\n")


def prompt(inst, call, session, include_context=False):
    message = call.get("message") or ""
    if session:
        return message + "\n"
    parts = [Path(call["prompt_file"]).read_text(encoding="utf-8")]
    if message:
        parts.append(message)
    if include_context and call["job"] == "task":
        try:
            head = context(inst["_api"], call["cwd"]).strip()
        except Exception as exc:
            inst["_warning"] = f"context unavailable ({type(exc).__name__})"
        else:
            if head:
                parts.insert(0, head)
                inst["_index"] = True
    return "\n\n---\n\n".join(parts) + "\n"


def launch(inst, call, env, argv, stdin, native, resume):
    exe = tools.find_exe(argv[0])
    if not exe:
        raise FileNotFoundError(argv[0])
    child = {**env, "ECHO_AGENT_SESSION": native or "", "ECHO_AGENT_RESUME": resume or ""}
    if inst.get("_index"):
        child[INDEX_ENV] = "prompt"
    with open(call["log"], "w", encoding="utf-8") as out:
        if inst.get("_warning"):
            print("[agents]", inst["_warning"], file=out, flush=True)
        proc = process.spawn([exe, *argv[1:]], call["cwd"], out, child, stdin, inst.get("_started"))
    return proc, native


def events(log):
    with open(log, encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                yield entry


def limits_for(inst, source, account, windows):
    return {"source": source, "account": account, **selection.windows_for(inst, windows, selection.now())}


def final_error(log, code, error_of):
    """Only a terminal error event or a failed process's last diagnostic is evidence."""
    error = diagnostic = None
    malformed = False
    with open(log, encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except ValueError:
                if line.lstrip().startswith("{"):
                    malformed = True
                diagnostic = line.strip()
                continue
            if isinstance(event, dict):
                detail = error_of(event)
                if detail is not None:
                    error = detail
    if error == "" and not malformed:
        return {"kind": "other"}
    if not error:
        if not code or not diagnostic:
            return {"kind": "other", "failed": True, "reason": "missing or incomplete CLI result"}
        error = diagnostic
    if isinstance(error, (dict, list)):
        error = json.dumps(error)
    now = datetime.now(timezone.utc)
    reset = tools.usage_limit(str(error), pause_minutes=0, now=now)
    if reset:
        return {"kind": "limit", "resets_at": reset.isoformat() if reset > now else None}
    return {"kind": "network" if tools.network_error(str(error)) else "other", "failed": True}


def transcript(pattern, inst, session):
    return next(Path(inst["home"]).glob(pattern.format(session)), None)


def export_transcript(pattern, inst, session, convert):
    path = transcript(pattern, inst, session)
    if not path:
        raise FileNotFoundError("missing native session")
    return history.export(inst, history.read(path, convert, inst.get("_invalid")))


def safe_point(pattern, inst, session, tool_events):
    """Scan every record: parallel calls can span arbitrarily large tool output."""
    pending = set()
    seen = False
    try:
        chat = transcript(pattern, inst, session)
        if not chat:
            return False
        with chat.open(encoding="utf-8") as stream:
            for line in stream:
                record = json.loads(line)
                if not isinstance(record, dict) or not record.get("type"):
                    return False
                seen = True
                for opened, key in tool_events(record):
                    if not key:
                        return False
                    if opened:
                        if key in pending:
                            return False
                        pending.add(key)
                    elif key in pending:
                        pending.remove(key)
                    else:
                        return False
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return False
    return seen and not pending


SPEND_KEYS = ("input", "output", "reasoning", "cache_read", "cache_write")


def spend_window(since, until):
    t0 = datetime.fromisoformat(since)
    t1 = datetime.fromisoformat(until) if until else datetime.now(timezone.utc)
    return t0, t1, dict.fromkeys(SPEND_KEYS, 0) | {"messages": 0, "cost": None}


def pending_since(chat, tool_events):
    """Recent unfinished calls in a native transcript, for the runner's command watchdog."""
    pending = {}
    with chat.open("rb") as stream:
        stream.seek(max(0, chat.stat().st_size - 256 * 1024))
        for line in stream:
            try:
                entry = json.loads(line)
                for opened, key in tool_events(entry):
                    if opened:
                        pending[key] = entry.get("timestamp", "")
                    else:
                        pending.pop(key, None)
            except (ValueError, AttributeError, KeyError, TypeError):
                continue
    return min(pending.values(), default=None)
