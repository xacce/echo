"""OpenCode. The XDG data root holds the provider accounts and session database."""
import json
import os
import sqlite3
import tempfile
import uuid
from contextlib import closing
from pathlib import Path

from . import common
from .common import events, export, launch, probe


def env(inst):
    return common.environment(inst, {"XDG_DATA_HOME": inst["home"],
                                     "OPENCODE_DB": str(Path(inst["home"]) / "opencode/opencode.db")},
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
                account = {"provider": provider.get("id"), "label": connection.get("label")}
                if connection.get("id"):
                    account["id"] = connection["id"]
                active.append(account)
    active.sort(key=lambda account: json.dumps(account, sort_keys=True))
    inst["_account"] = active
    return bool(active)


def model_account(inst, model):
    provider, sep, _ = model["model"].partition("/")
    available = [a for a in inst["_account"] if not sep or a["provider"] == provider]
    return available or None


def limits(inst):
    if "_account" not in inst:
        health(inst)
    return {"remaining": None, "resets_at": None, "source": "opencode auth list", "account": inst.get("_account")}


def start(inst, model, call, session=None):
    sid = session or "ses_echo" + uuid.uuid4().hex
    target = model["model"] + ("#" + model["effort"] if model.get("effort") else "")
    argv = ["opencode", "run", "--standalone", "-m", target, "--session", sid]
    argv += ["--auto"] if call["tools"] else ["--format", "json"]
    # A .cmd shim cannot carry a multiline prompt. Never derive the filename from the log.
    text = common.prompt(inst, call, session, include_context=True)
    fd, path = tempfile.mkstemp(dir=Path(call["log"]).parent, prefix="echo-", suffix=".task.md")
    inst["_attachment"] = Path(path)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(text)
    argv += ["-f", path, "Execute the task in the attached file."]
    return launch(inst, call, env(inst), argv, None, sid, session)


def resume(inst, model, session, message):
    return start(inst, model, dict(inst["_call"], message=message), session)


def classify(inst, log, code):
    def error_of(event):
        if event.get("type") in ("error", "session.error"):
            return event.get("error") or event.get("message") or "request failed"

    return common.final_error(log, code, error_of)


def reply(inst, log):
    return "".join((e.get("part") or {}).get("text", "") for e in events(log) if e.get("type") == "text").strip()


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
    return None
