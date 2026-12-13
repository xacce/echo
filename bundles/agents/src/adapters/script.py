"""A unit command on the caller's set, with the prompt on stdin."""
import json

from .. import run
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


def start(inst, model, call):
    return launch(inst, {"model": inst["command"]}, call, {})


def resume(inst, model, session, message):
    return launch(inst, {"model": inst["command"]}, dict(inst["_call"], message=message), {}, session=session)


def classify(inst, log, code):
    return {"kind": "other"}


def safe_point(inst, session):
    return False


def spend(inst, session, since, until):
    return None


def reply(inst, log):
    return run.reply({"backend": inst["type"], "log": log})
