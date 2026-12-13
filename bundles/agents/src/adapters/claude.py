"""Claude Code. auth status identifies the account. Quota arrives only on a live stream."""
import json
from functools import partial

from . import common
from .common import events, export, launch, limits_for, probe

safe_point = partial(common.safe_point, "projects/*/{}.jsonl")
spend = partial(common.spend, "projects/*/{}.jsonl")


def env(inst):
    return {"CLAUDE_CONFIG_DIR": inst["home"]}


def health(inst):
    status = probe("claude", env(inst), "auth", "status", "--json")
    if not status:
        return False
    account = json.loads(status)
    inst["_account"] = account.get("email")
    return account.get("loggedIn", True) and account.get("authMethod") != "none"


def limits(inst):
    if "_account" not in inst:
        health(inst)
    windows = {}
    if inst.get("_log"):
        for event in events(inst["_log"]):
            if event.get("type") == "rate_limit_event":
                info = event.get("rate_limit_info") or {}
                used = info.get("utilization")
                if info.get("status") == "rejected":
                    used = 1
                if used is not None:
                    windows[info.get("rateLimitType")] = (round(1 - used, 8), info.get("resetsAt"))
    return limits_for(inst, "claude stream-json", inst.get("_account"), windows.values())


def observed_limits(inst, log):
    return limits(dict(inst, _log=log))


def classify(inst, log, code):
    if code:
        for event in events(log):
            info = event.get("rate_limit_info") or {}
            if info.get("status") == "rejected":
                return {"kind": "limit"}
    return common.classify(inst, log, code)


def start(inst, model, call):
    return launch(inst, model, call, env(inst), ("--output-format", "stream-json", "--verbose"))


def resume(inst, model, session, message):
    return launch(inst, model, dict(inst["_call"], message=message), env(inst),
                  ("--output-format", "stream-json", "--verbose"), session)


def reply(inst, log):
    return next((e.get("result", "") for e in events(log) if e.get("type") == "result"), "")
