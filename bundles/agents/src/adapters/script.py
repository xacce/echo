"""A unit command on the caller's set, with the prompt on stdin."""
import json
import uuid
from pathlib import Path

from . import common
from .common import export, launch

modelless = True


def health(inst):
    name, command, *_ = inst["command"].split()
    for unit in inst["_api"].units():
        if unit.name == name:
            doc = json.loads(unit.resource("unit.json").read_text(encoding="utf-8-sig"))
            return command in doc.get("commands", {})
    return False


def limits(inst):
    return None


def start(inst, model, call, session=None):
    api = inst["_api"]
    unit, command, *args = inst["command"].split()
    root = api.git("rev-parse", "--show-toplevel", cwd=Path(call["cwd"]), check=False)
    try:
        argv = api.command(unit, command, args, build=call.get("build"), root=root or None)
    except api.EchoError:
        argv = api.command(unit, command, args, build=call.get("build"))
    env = common.environment(inst, {})
    return launch(inst, call, env, argv, common.prompt(inst, call, session), session or str(uuid.uuid4()), session)


def resume(inst, model, session, message):
    return start(inst, model, dict(inst["_call"], message=message), session)


def classify(inst, log, code):
    return {"kind": "other"}


def safe_point(inst, session):
    return False


def spend(inst, session, since, until):
    return None


def reply(inst, log):
    return Path(log).read_text(encoding="utf-8", errors="replace").strip()
