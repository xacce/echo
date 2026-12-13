"""OpenCode. The XDG data root holds the provider accounts and session database."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .. import run
from .common import classify, export, launch, probe


def env(inst):
    return {"XDG_DATA_HOME": inst["home"], "OPENCODE_DB": str(Path(inst["home"]) / "opencode/opencode.db")}


def health(inst):
    raw = probe("opencode", env(inst), "auth", "list", "--standalone", "--format", "json")
    if not raw:
        return False
    data = json.loads(raw)
    active = [(provider.get("id"), connection.get("label")) for provider in data
              for connection in provider.get("connections", []) if connection.get("active", True)]
    inst["_account"] = [{"provider": provider, "label": label} for provider, label in active if label] or None
    return bool(active)


def limits(inst):
    if "_account" not in inst:
        health(inst)
    return {"remaining": None, "resets_at": None, "source": "opencode auth list", "account": inst.get("_account")}


def start(inst, model, call):
    return launch(inst, model, call, env(inst), command=command)


def resume(inst, model, session, message):
    return launch(inst, model, dict(inst["_call"], message=message), env(inst), session=session, command=command)


def command(job, head, api):
    argv, stdin = run.command(job, head, api)
    if not job["tools"]:
        argv.remove("--auto")
    return argv, stdin


def reply(inst, log):
    return run.reply({"backend": inst["type"], "log": log})


def safe_point(inst, session):
    db = Path(env(inst)["OPENCODE_DB"])
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            rows = conn.execute("SELECT data FROM session_part WHERE session_id=? AND type='tool'", (session,))
            return all(json.loads(data)["state"]["status"] not in ("pending", "running") for data, in rows)
    except (sqlite3.Error, ValueError, KeyError):
        return False


def spend(inst, session, since, until):
    return None
