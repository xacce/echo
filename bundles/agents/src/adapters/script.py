"""A unit command on the caller's set, with the prompt on stdin."""
import json
import uuid
from pathlib import Path

from .. import process
from .. import history
from . import common
from .common import launch

modelless = True


def session_binding(inst):
    return inst["command"].split()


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
    top = process.worktree(api, call["cwd"]) if session else inst["_baseline"]["root"]
    root = top or str(api.project.root)
    inst["_event"]("worktree", root=root, in_git=bool(top))
    try:
        argv = api.command(unit, command, args, build=call.get("build"), root=root)
    except api.EchoError:
        directory = api.git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=Path(root), check=False)
        same = directory and Path(directory).resolve() == Path(api.project.common_dir).resolve()
        inst["_failure"] = common.Failure.COMMAND if same else common.Failure.WORKTREE
        raise
    env = common.environment(inst, {})
    return launch(inst, call, env, argv, common.prompt(inst, call, session), session or str(uuid.uuid4()), session)


resume = common.resume_with(start)


def classify(inst, log, code):
    return {"kind": "other"}


def safe_point(inst, session):
    return False


def spend(inst, session, since, until):
    return None


def reply(inst, log):
    return Path(log).read_text(encoding="utf-8", errors="replace").strip()


def export(inst, session):
    call = inst["_call"]
    return history.export(inst, [{"role": "user", "text": common.prompt(inst, call, call.get("session"))},
                                 {"role": "assistant", "text": reply(inst, call["log"])}])
