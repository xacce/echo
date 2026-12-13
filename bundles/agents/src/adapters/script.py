"""A unit command on the caller's set, with the prompt on stdin."""
from .. import run
from .common import export, launch

modelless = True


def health(inst):
    return inst["command"].split()[0] in {u.name for u in inst["_api"].units()}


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
