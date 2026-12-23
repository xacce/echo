"""OpenCode. The XDG data root holds the provider accounts and session database."""
import json
import os
import sqlite3
import tempfile
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .. import history
from . import common
from .common import events, launch, probe


# opencode has no flag that turns tools off: a call without tools runs as this agent, every permission denied.
# opencode then sends the model no tool at all (checked on opencode 2.4.5).
NO_TOOLS_AGENT = "echo-no-tools"
NO_TOOLS_CONFIG = json.dumps({"agent": {NO_TOOLS_AGENT: {"mode": "primary", "permission": {"*": "deny"}}}})

# A provider served by another integration's connection: opencode's GET /api/provider names it as integrationID
# (checked on opencode 2.4.5). A one-shot --standalone server answers that request before its providers are loaded.
SERVED_BY = {"opencode-go": "opencode"}


def env(inst):
    return common.environment(inst, {"XDG_DATA_HOME": inst["home"],
                                     "OPENCODE_DB": str(Path(inst["home"]) / "opencode/opencode.db"),
                                     "OPENCODE_CONFIG_CONTENT": NO_TOOLS_CONFIG},
                              prefixes=("OPENCODE_", "OPENAI_", "ANTHROPIC_", "CODEX_", "CLAUDE_CODE_"),
                              provider_keys=True)


def health(inst):
    raw = probe(inst, env(inst), "auth", "list", "--standalone", "--format", "json")
    if not raw:
        return False
    data = json.loads(raw)
    active = []
    for provider in data:
        for connection in provider.get("connections", []):
            if connection.get("active", True):
                active.append({"provider": provider["id"], "id": connection.get("id")})
    inst["_connections"] = active
    inst.pop("_models", None)
    return bool(active)


def runnable(inst, name):
    """opencode's own list of the models it can run (`opencode models`), read once per health check."""
    if "_models" not in inst:
        raw = probe(inst, env(inst), "models", "--standalone")
        inst["_models"] = set(raw.split()) if raw else set()
    return name in inst["_models"]


def model_account(inst, model):
    provider, sep, _ = model["model"].partition("/")
    available = [a for a in inst["_connections"] if not sep or a["provider"] == provider]
    if not available and provider in SERVED_BY:
        available = [a for a in inst["_connections"] if a["provider"] == SERVED_BY[provider]]
    if not available and sep and runnable(inst, model["model"]):
        # A connection may serve another provider's models: opencode lists the model, and with one connection
        # it is the one that serves it.
        if len(inst["_connections"]) != 1:
            return None, "ambiguous provider connections"
        available = inst["_connections"]
    if not available:
        return None, "model provider unavailable"
    if len(available) != 1:
        return None, "ambiguous provider connections"
    # Without a stable connection id a fresh call is possible, but resume cannot prove identity.
    return available[0], ""


def limits(inst):
    return {"remaining": None, "resets_at": None, "source": "opencode auth list", "account": inst.get("_account")}


def start(inst, model, call, session=None):
    sid = session or "ses_echo" + uuid.uuid4().hex
    target = model["model"] + ("#" + model["effort"] if model.get("effort") else "")
    argv = ["opencode", "run", "--standalone", "-m", target, "--session", sid]
    if not call["tools"]:
        argv += ["--agent", NO_TOOLS_AGENT]
    argv += ["--auto", "--format", "json"]
    # A .cmd shim cannot carry a multiline prompt. Never derive the filename from the log.
    text = common.prompt(inst, call, session, include_context=True)
    fd, path = tempfile.mkstemp(dir=Path(call["log"]).parent, prefix="echo-", suffix=".task.md")
    inst["_attachment"] = Path(path)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(text)
    argv += ["-f", path, "Execute the task in the attached file."]
    return launch(inst, call, env(inst), argv, None, sid, session)


resume = common.resume_with(start)


def classify(inst, log, code):
    def error_of(event):
        if event.get("type") == "step_finish" and (event.get("part") or {}).get("reason") == "stop" and not code:
            return ""
        if event.get("type") in ("error", "session.error"):
            return event.get("error") or event.get("message") or "request failed"

    return common.final_error(log, code, error_of)


def opened(inst, session, log):
    return any(e.get("type") in ("step_start", "text", "tool_use") and
               (e.get("sessionID") or (e.get("part") or {}).get("sessionID")) == session for e in events(log))


def reply(inst, log):
    return "".join((e.get("part") or {}).get("text", "") for e in events(log) if e.get("type") == "text").strip()


def final_event(inst, log):
    return any(e.get("type") == "step_finish" and (e.get("part") or {}).get("reason") == "stop"
               for e in events(log))


def safe_point(inst, session):
    db = Path(env(inst)["OPENCODE_DB"])
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            rows = conn.execute("SELECT type, data FROM session_part WHERE session_id=?", (session,))
            seen = False
            for kind, data in rows:
                seen = True
                if kind == "tool" and json.loads(data)["state"]["status"] not in ("completed", "error"):
                    return False
            return seen
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        return False


def spend(inst, session, since, until):
    return read_spend(Path(env(inst)["OPENCODE_DB"]), session, since, until)


def read_spend(db, session, since, until):
    t0, t1, out = common.spend_window(since, until)
    if not db.exists():
        return None
    try:
        c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            rows = c.execute("SELECT data FROM session_message WHERE session_id=? AND type='assistant' AND "
                             "time_created>=? AND time_created<=?",
                             (session, int(t0.timestamp() * 1000), int(t1.timestamp() * 1000))).fetchall()
        finally:
            c.close()
    except sqlite3.Error:
        return None
    for (data,) in rows:
        d = json.loads(data)
        tokens = d.get("tokens") or {}
        cache = tokens.get("cache") or {}
        for k, v in (("input", tokens.get("input")), ("output", tokens.get("output")),
                     ("reasoning", tokens.get("reasoning")), ("cache_read", cache.get("read")),
                     ("cache_write", cache.get("write"))):
            out[k] += v or 0
        if d.get("cost") is not None:
            out["cost"] = (out["cost"] or 0) + d["cost"]
        out["messages"] += 1
    return out


def visible(inst, session):
    db = Path(env(inst)["OPENCODE_DB"])
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        rows = conn.execute("SELECT m.type, p.type, p.data, p.time_created FROM session_part p "
                            "JOIN session_message m ON p.message_id=m.id AND p.session_id=m.session_id "
                            "WHERE p.session_id=? ORDER BY p.time_created, p.id", (session,))
        for role, kind, raw, created in rows:
            try:
                data = json.loads(raw)
                if kind == "text" and role in ("assistant", "user"):
                    yield {"role": role, "text": data["text"],
                           "at": datetime.fromtimestamp(created / 1000, timezone.utc).isoformat()}
                elif kind == "tool":
                    state = data["state"]
                    key = data.get("callID") or data["id"]
                    yield history.tool(key, data["tool"], state.get("input", ""))
                    if state["status"] in ("completed", "error"):
                        yield {"role": "tool_result", "id": key, "output": state.get("output", state.get("error", ""))}
            except (TypeError, ValueError, KeyError, AttributeError, OSError, OverflowError):
                if invalid := inst.get("_invalid"):
                    invalid()


def export(inst, session):
    return history.export(inst, visible(inst, session))


def activity(inst, session) -> str | None:
    db = Path(env(inst)["OPENCODE_DB"])
    if not db.exists():
        return None
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=.2)) as c:
            rows = c.execute("SELECT time_created, data FROM session_part WHERE session_id=? AND type='tool' "
                             "ORDER BY time_created DESC LIMIT 50", (session,)).fetchall()
    except sqlite3.Error:
        return None
    times = [t for t, data in rows if json.loads(data).get("state", {}).get("status") in ("pending", "running")]
    if not times:
        return None
    return datetime.fromtimestamp(min(times) / 1000, timezone.utc).isoformat(timespec="seconds")
