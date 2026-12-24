"""Claude Code. auth status identifies the account. Quota arrives only on a live stream."""
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .. import history
from . import common
from .common import events, launch, limits_for, probe

PATTERN = "projects/*/{}.jsonl"
DISALLOWED_TOOLS = ("ScheduleWakeup", "CronCreate", "CronDelete", "Monitor", "RemoteTrigger")


def env(inst):
    overrides = {"CLAUDE_CONFIG_DIR": inst["home"]}
    if ttl := inst.get("_call", {}).get("ttl"):
        overrides["CLAUDE_CODE_PROMPT_CACHE_TTL"] = ttl
    return common.environment(inst, overrides,
                              prefixes=("ANTHROPIC_", "CLAUDE_CODE_", "CLAUDE_CONFIG_"),
                              protected=("CLAUDECODE",))


def health(inst):
    status = probe(inst, env(inst), "auth", "status", "--json")
    if not status:
        return False
    account = json.loads(status)
    if not isinstance(account, dict) or account.get("loggedIn") is not True or account.get("authMethod") == "none":
        inst["_health_error"] = "claude auth status did not confirm login"
        return False
    inst["_account"] = account.get("email")
    return True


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
        if event.get("type") == "result" and isinstance(event.get("result"), str) and not code:
            return ""
        if event.get("type") == "error":
            return event.get("error") or event.get("message") or "request failed"

    failure = common.final_error(log, code, error_of)
    if rejected:
        reset = max((value for value in rejected if value), default=None)
        return {"kind": "limit", "resets_at": datetime.fromtimestamp(reset, timezone.utc).isoformat()
                if reset else failure.get("resets_at")}
    return failure


def agent_files_disabled(api):
    """Without the SessionStart hook, the first task prompt must carry the context."""
    local = next((unit for unit in api.units() if unit.name == "local"), None)
    if local is None:
        return False
    doc = json.loads(local.resource("unit.json").read_text(encoding="utf-8-sig"))
    return "agents:agent-files" in doc.get("disable", [])


def start(inst, model, call, session=None):
    sid = session or str(uuid.uuid4())
    argv = ["claude", "-p", "--model", model["model"], "--output-format", "stream-json", "--verbose"]
    argv += ["--dangerously-skip-permissions"] if call["tools"] else ["--tools", ""]
    argv += ["--resume" if session else "--session-id", sid]
    if model.get("effort"):
        argv += ["--effort", model["effort"]]
    argv += ["--disallowedTools", *DISALLOWED_TOOLS]
    include_context = not session and call.get("job") == "task" and agent_files_disabled(inst["_api"])
    text = common.prompt(inst, call, session, include_context=include_context)
    return launch(inst, call, env(inst), argv, text, sid, session)


resume = common.resume_with(start)


def opened(inst, session, log):
    return any(e.get("type") == "system" and e.get("subtype") == "init" and e.get("session_id") == session
               for e in events(log))


def reply(inst, log):
    return next((e.get("result", "") for e in events(log) if e.get("type") == "result"), "")


def final_event(inst, log):
    return any(e.get("type") == "result" for e in events(log))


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


def spend(inst, session, since, until):
    chat = common.transcript(PATTERN, inst, session)
    return read_spend(chat, since, until) if chat else None


def read_spend(chat, since, until):
    t0, t1, out = common.spend_window(since, until)
    seen: dict[str, dict] = {}
    for line in Path(chat).read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        msg = e.get("message") if isinstance(e, dict) and e.get("type") == "assistant" else None
        if not isinstance(msg, dict) or not msg.get("usage") or not e.get("timestamp"):
            continue
        if t0 <= datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")) <= t1:
            seen[msg.get("id") or str(len(seen))] = {**msg["usage"], "_cost": e.get("costUSD")}
    for u in seen.values():
        out["input"] += u.get("input_tokens") or 0
        out["output"] += u.get("output_tokens") or 0
        out["reasoning"] += (u.get("output_tokens_details") or {}).get("thinking_tokens") or 0
        out["cache_read"] += u.get("cache_read_input_tokens") or 0
        out["cache_write"] += u.get("cache_creation_input_tokens") or 0
        if u["_cost"] is not None:
            out["cost"] = (out["cost"] or 0) + u["_cost"]
    out["messages"] = len(seen)
    return out


def visible(record):
    role = record.get("type")
    if role not in ("assistant", "user"):
        return
    content = record["message"]["content"]
    for part in [{"type": "text", "text": content}] if isinstance(content, str) else content:
        if part["type"] == "text":
            yield {"role": role, "text": part["text"], "at": record.get("timestamp")}
        elif part["type"] == "tool_use":
            yield history.tool(part["id"], part["name"], part["input"])
        elif part["type"] == "tool_result":
            output = part.get("content", "")
            if isinstance(output, list):
                output = "\n".join(p["text"] for p in output if p.get("type") == "text")
            yield {"role": "tool_result", "id": part["tool_use_id"], "output": output,
                   "cut": part["tool_use_id"] in record.get("echo_cut", [])}


def export(inst, session):
    return common.export_transcript(PATTERN, inst, session, visible)


def blocks(path):
    for row in history.native_rows(path):
        role = row["role"]
        if role == "tool_call":
            role = "assistant"
            try:
                args = json.loads(row["input"])
            except ValueError:
                args = None
            part = {"type": "tool_use", "id": row["id"], "name": row["tool"],
                    "input": args if isinstance(args, dict) else {"input": row["input"]}}
        elif role == "tool_result":
            role = "user"
            part = {"type": "tool_result", "tool_use_id": row["id"], "content": row["output"]}
        else:
            part = {"type": "text", "text": row["text"]}
        yield role, part, row


def imported(path, sid, cwd):
    # Claude resolves tools against the immediately preceding assistant message.
    # Group concurrent calls and all their results before emitting the next turn.
    from itertools import groupby
    parent = None
    pending = set()
    for role, group in groupby(blocks(path), key=lambda block: block[0]):
        parts = list(group)
        if role == "assistant":
            pending = {r["id"] for _, _, r in parts if r["role"] == "tool_call"}
        else:
            results = [i for i, (_, _, r) in enumerate(parts) if r["role"] == "tool_result"]
            if results != list(range(len(pending))) or {parts[i][2]["id"] for i in results} != pending:
                raise ValueError("tool results must immediately follow their Claude assistant group")
            pending.clear()
        row = parts[0][2]
        cuts = [r["id"] for _, _, r in parts if r.get("cut")]
        uid = str(uuid.uuid4())
        yield {"type": role, "echo_cut": cuts, "uuid": uid, "parentUuid": parent, "sessionId": sid, "cwd": cwd,
               "timestamp": row.get("at") or history.now(), "isSidechain": False, "userType": "external",
               "message": {"role": role, "content": [part for _, part, _ in parts]}}
        parent = uid
    if pending:
        raise ValueError("missing Claude tool results")


def import_(inst, path):
    sid = str(uuid.uuid4())
    cwd = inst["_call"]["cwd"]
    folder = Path(inst["home"]) / "projects" / re.sub("[^A-Za-z0-9]", "-", cwd)
    history.stage(inst, folder / (sid + ".jsonl"), imported(path, sid, cwd))
    return sid
