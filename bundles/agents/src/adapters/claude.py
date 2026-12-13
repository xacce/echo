"""Claude Code. auth status identifies the account. Quota arrives only on a live stream."""
import json
import uuid
from datetime import datetime, timezone
from functools import partial

from . import common
from .common import events, export, launch, limits_for, probe

PATTERN = "projects/*/{}.jsonl"
spend = partial(common.spend, PATTERN)


def env(inst):
    return common.environment(inst, {"CLAUDE_CONFIG_DIR": inst["home"]},
                              prefixes=("ANTHROPIC_", "CLAUDE_CODE_", "CLAUDE_CONFIG_"),
                              protected=("CLAUDECODE",))


def health(inst):
    status = probe(inst, env(inst), "auth", "status", "--json")
    if not status:
        return False
    account = json.loads(status)
    inst["_account"] = account.get("email")
    return account.get("loggedIn", True) and account.get("authMethod") != "none"


def limits(inst):
    if "_account" not in inst:
        health(inst)
    return limits_for(inst, "claude stream-json", inst.get("_account"), [])


def observed_limits(inst, log):
    windows = {}
    for event in events(log):
        if event.get("type") == "rate_limit_event":
            info = event.get("rate_limit_info") or {}
            used = 1 if info.get("status") == "rejected" else info.get("utilization")
            if used is not None:
                windows[info.get("rateLimitType")] = (round(1 - used, 8), info.get("resetsAt"))
    return limits_for(inst, "claude stream-json", inst.get("_account"), windows.values())


def classify(inst, log, code):
    rejected = []

    def error_of(event):
        if event.get("type") == "rate_limit_event":
            info = event.get("rate_limit_info") or {}
            if info.get("status") == "rejected":
                rejected.append(info.get("resetsAt"))
        if event.get("type") == "result" and (event.get("is_error") or event.get("subtype", "").startswith("error")):
            return event.get("result") or event.get("errors") or "request failed"
        if event.get("type") == "result" and not code:
            return ""
        if event.get("type") == "error":
            return event.get("error") or event.get("message") or "request failed"

    failure = common.final_error(log, code, error_of)
    if rejected:
        reset = max((value for value in rejected if value), default=None)
        return {"kind": "limit", "resets_at": datetime.fromtimestamp(reset, timezone.utc).isoformat()
                if reset else failure.get("resets_at")}
    return failure


def start(inst, model, call, session=None):
    sid = session or str(uuid.uuid4())
    argv = ["claude", "-p", "--model", model["model"], "--output-format", "stream-json", "--verbose"]
    argv += ["--dangerously-skip-permissions"] if call["tools"] else ["--tools", ""]
    argv += ["--resume" if session else "--session-id", sid]
    if model.get("effort"):
        argv += ["--effort", model["effort"]]
    return launch(inst, call, env(inst), argv, common.prompt(inst, call, session), sid, session)


def resume(inst, model, session, message):
    return start(inst, model, dict(inst["_call"], message=message), session)


def reply(inst, log):
    return next((e.get("result", "") for e in events(log) if e.get("type") == "result"), "")


def tool_events(record):
    content = record.get("message", {}).get("content", [])
    if isinstance(content, list):
        for part in content:
            if part.get("type") == "tool_use":
                yield True, part.get("id")
            elif part.get("type") == "tool_result":
                yield False, part.get("tool_use_id")


def safe_point(inst, session):
    return common.safe_point(PATTERN, inst, session, tool_events)
