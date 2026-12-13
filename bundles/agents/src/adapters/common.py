"""Process and transcript helpers shared only by the built-in adapters."""
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .. import process, run
from ..session import INDEX_ENV, JOB_ENV, context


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
        if name in protected or name.startswith(prefixes) or name in (INDEX_ENV, "CLAUDE_PROJECT_DIR"):
            return False
        return not (provider_keys and name.endswith(("_API_KEY", "_ACCESS_KEY", "_AUTH_TOKEN", "_API_TOKEN")))

    child = {k: v for k, v in {**base, **additions}.items() if keep(k)}
    child.update(overrides)
    child[JOB_ENV] = call.get("job", "tool")
    inst["_env"] = child
    return child


def probe(inst, env, *args):
    exe = run.find_exe(inst["type"])
    if not exe:
        return None
    result = subprocess.run([exe, *args], env=env, cwd=inst.get("_call", {}).get("cwd"),
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                            encoding="utf-8", errors="replace")
    return result.stdout if result.returncode == 0 else None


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
    exe = run.find_exe(argv[0])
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
    now = datetime.now(timezone.utc).timestamp()
    active = [(max(0, left), reset) for left, reset in windows if reset is None or reset > now]
    remaining = min((left for left, _ in active), default=None)
    blocked = [reset for left, reset in active if reset and (left == 0 or left < inst["handoff_at"])]
    reset = datetime.fromtimestamp(max(blocked), timezone.utc).isoformat() if blocked else None
    return {"remaining": remaining, "resets_at": reset, "source": source, "account": account, "windows": active}


def final_error(log, code, error_of):
    """Only a terminal error event or a failed process's last diagnostic is evidence."""
    error = None
    with open(log, encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except ValueError:
                if code:
                    error = line.strip()
                continue
            if isinstance(event, dict):
                detail = error_of(event)
                if detail is not None:
                    error = detail
    if error is None or error == "":
        return {"kind": "other"}
    if isinstance(error, (dict, list)):
        error = json.dumps(error)
    now = datetime.now(timezone.utc)
    reset = run.usage_limit(str(error), pause_minutes=0, now=now)
    if reset:
        return {"kind": "limit", "resets_at": reset.isoformat() if reset > now else None}
    return {"kind": "network" if run.network_error(str(error)) else "other", "failed": True}


def transcript(pattern, inst, session):
    return next(Path(inst["home"]).glob(pattern.format(session)), None)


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
                        pending.add(key)
                    else:
                        pending.discard(key)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return False
    return seen and not pending


def spend(pattern, inst, session, since, until):
    return run.spend(inst["type"], session, transcript(pattern, inst, session), since, until)


def export(inst, session):
    raise NotImplementedError("common session history is not available yet")
