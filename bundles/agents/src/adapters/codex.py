"""Codex. Ask the CLI's app-server for the current account and its ChatGPT quota."""
import json
import os
import subprocess
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from .. import process
from .. import history
from . import common, tools
from .common import events, launch, limits_for, probe

PATTERN = "sessions/*/*/*/rollout-*-{}.jsonl"
# codex has no mode without tools: the model's catalog entry fixes its tool set (exec, apply_patch, collaboration).
# A call without tools runs where no tool can act: a read-only sandbox, no user config (its MCP servers, plugins),
# and every feature that runs code, reaches the network or drives the desktop off (checked on codex 0.167).
NO_TOOLS_FEATURES = ("shell_tool", "unified_exec", "code_mode_host", "apps", "plugins", "browser_use",
                     "browser_use_external", "in_app_browser", "computer_use", "image_generation", "multi_agent",
                     "multi_agent_v2", "goals", "tool_suggest", "skill_search", "hooks", "memories")
NO_TOOLS_ARGS = ["--ignore-user-config", "--ignore-rules", "-s", "read-only", "-c", 'approval_policy="never"',
                 "-c", 'web_search="disabled"'] + [a for f in NO_TOOLS_FEATURES for a in ("--disable", f)]


def env(inst):
    return common.environment(inst, {"CODEX_HOME": inst["home"]}, prefixes=("CODEX_", "OPENAI_"))


def health(inst):
    if probe(inst, env(inst), "login", "status") is None:
        return False
    # Read identity on every check, request quota on this connection only when needed.
    inst["_account"] = None
    try:
        inst["_limits"] = read_limits(inst)
    except (OSError, EOFError, ValueError):
        inst["_health_error"] = "codex app-server check failed"
        return False
    return True


class Unsupported(Exception):
    """The server explicitly reports method not found."""


def request(proc, method, seq=None, **params):
    data = {"method": method, "params": params}
    if seq is not None:
        data["id"] = seq
    print(json.dumps(data), file=proc.stdin, flush=True)
    if seq is not None:
        for line in proc.stdout:
            response = json.loads(line)
            if response.get("id") == seq:
                if (response.get("error") or {}).get("code") == -32601:
                    raise Unsupported(method)
                if not isinstance(response.get("result"), dict):
                    raise ValueError("invalid app-server response")
                return response["result"]
        raise EOFError("codex app-server closed the connection")


def limits(inst):
    return inst["_limits"] if "_limits" in inst else read_limits(inst)


def read_limits(inst):
    exe = tools.find_exe("codex")
    if not exe:
        raise FileNotFoundError("codex")
    try:
        account, data = account_limits(exe, inst)
    except Unsupported:
        return None
    rates = data.get("rateLimits") or (data.get("rateLimitsByLimitId") or {}).get("codex") or {}
    windows = []
    for key in ("primary", "secondary"):
        window = rates.get(key) or {}
        if window.get("usedPercent") is not None:
            windows.append(((100 - window["usedPercent"]) / 100, window.get("resetsAt")))
    return limits_for(inst, "codex account/rateLimits/read", account.get("email"), windows)


def account_limits(exe, inst):
    with subprocess.Popen(process.contained_argv([exe, "app-server"]), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=env(inst), cwd=inst.get("_call", {}).get("cwd"), encoding="utf-8",
                          start_new_session=os.name != "nt") as proc:
        done = threading.Event()
        watcher = threading.Thread(target=common.stop_late, args=(inst, proc, common.CLI_SECONDS, done.is_set),
                                 daemon=True)
        watcher.start()
        try:
            request(proc, "initialize", 0, clientInfo={"name": "echo", "title": "echo", "version": "1"})
            request(proc, "initialized")
            account = request(proc, "account/read", 1, refreshToken=False).get("account") or {}
            if not account.get("email") and account.get("type") != "apiKey":
                raise ValueError("missing account")
            inst["_account"] = account.get("email")
            due = inst.get("_poll_due")
            data = {}
            if inst["_account"] and (due is None or due()):
                try:
                    data = request(proc, "account/rateLimits/read", 2)
                except Unsupported:
                    pass
                else:
                    if not (data.get("rateLimits") or data.get("rateLimitsByLimitId")):
                        raise ValueError("missing quota response")
        finally:
            done.set()
            watcher.join()
            proc.stdin.close()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.end(proc)
    return account, data


def start(inst, model, call, session=None):
    argv = ["codex", "exec"] + (["resume", session] if session else [])
    provider, _, local = model["model"].partition("/")
    if provider in ("ollama", "lmstudio") and local:
        argv += ["--oss", "--local-provider", provider, "-m", local]
    else:
        argv += ["-m", model["model"]]
    argv += ["--skip-git-repo-check", "--json"]
    argv += ["--dangerously-bypass-approvals-and-sandbox"] if call["tools"] else NO_TOOLS_ARGS
    if model.get("effort"):
        argv += ["-c", "model_reasoning_effort=" + model["effort"]]
    text = common.prompt(inst, call, session, include_context=True)
    proc, _ = launch(inst, call, env(inst), argv + ["-"], text, session, session)
    if session:
        return proc, session
    # A slow launch or early failure may have no thread yet. Recheck on exit in that case.
    deadline = time.monotonic() + common.budget(inst, min(5, call.get("timeout") or 5))
    while proc.poll() is None and time.monotonic() < deadline:
        sid = session_id(inst, call["log"])
        if sid:
            return proc, sid
        time.sleep(0.05)
    return proc, session_id(inst, call["log"])


resume = common.resume_with(start)


def classify(inst, log, code):
    thread = None

    def error_of(event):
        nonlocal thread
        if event.get("type") == "thread.started":
            thread = event.get("thread_id")
        if event.get("type") in ("error", "turn.failed"):
            return event.get("error") or event.get("message") or "request failed"
        if event.get("type") == "turn.completed" and isinstance(thread, str) and thread and not code:
            return ""

    return common.final_error(log, code, error_of)


def tool_events(record):
    if record.get("type") == "response_item":
        item = record["payload"]
        kind = item.get("type")
        for name in ("function_call", "custom_tool_call", "local_shell_call"):
            if kind in (name, name + "_output"):
                yield kind == name, item.get("call_id")


def safe_point(inst, session):
    return common.safe_point(PATTERN, inst, session, tool_events)


def session_id(inst, log):
    # exec creates the thread itself and reports its id in the first event.
    return next((e.get("thread_id") for e in events(log) if e.get("type") == "thread.started"), None)


def opened(inst, session, log):
    return session_id(inst, log) == session


def reply(inst, log):
    answer = ""
    for event in events(log):
        item = event.get("item") or {}
        if event.get("type") == "item.completed" and item.get("type") == "agent_message":
            answer = item.get("text", "")
    return answer


def final_event(inst, log):
    return any(e.get("type") == "turn.completed" for e in events(log))


def spend(inst, session, since, until):
    chat = common.transcript(PATTERN, inst, session)
    return read_spend(chat, since, until) if chat else None


def read_spend(chat, since, until):
    return codex_spend(chat, *common.spend_window(since, until))


def codex_spend(chat: Path, t0: datetime, t1: datetime, out: dict) -> dict:
    """The spend of codex's transcript between t0 and t1: a `token_count` event per turn."""
    for line in chat.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        payload = e.get("payload") if isinstance(e, dict) else None
        if not isinstance(payload, dict) or payload.get("type") != "token_count" or not e.get("timestamp"):
            continue
        u = (payload.get("info") or {}).get("last_token_usage")
        if not u or not t0 <= datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")) <= t1:
            continue
        cached = u.get("cached_input_tokens") or 0
        out["input"] += (u.get("input_tokens") or 0) - cached
        out["cache_read"] += cached
        out["cache_write"] += u.get("cache_write_input_tokens") or 0
        out["output"] += u.get("output_tokens") or 0
        out["reasoning"] += u.get("reasoning_output_tokens") or 0
        out["messages"] += 1
    return out


def visible(record):
    if record.get("type") != "response_item":
        return
    item = record["payload"]
    kind = item["type"]
    if kind == "message" and item["role"] in ("user", "assistant"):
        for part in item["content"]:
            if part["type"] in ("input_text", "output_text"):
                yield {"role": item["role"], "text": part["text"], "at": record.get("timestamp")}
    for opened, key in tool_events(record):
        if opened:
            args = item.get("arguments", item.get("input", item.get("action", "")))
            yield history.tool(key, item.get("name", kind), args)
        else:
            yield {"role": "tool_result", "id": key, "output": item["output"], "cut": record.get("echo_cut")}


def export(inst, session):
    return common.export_transcript(PATTERN, inst, session, visible)


def imported(path, sid, cwd, stamp):
    yield {"type": "session_meta", "timestamp": stamp,
           "payload": {"id": sid, "timestamp": stamp, "cwd": cwd, "originator": "echo",
                       "cli_version": "0.0.0", "source": "exec"}}
    for row in history.native_rows(path):
        role = row["role"]
        if role == "tool_call":
            item = {"type": "function_call", "name": row["tool"], "arguments": row["input"], "call_id": row["id"]}
        elif role == "tool_result":
            item = {"type": "function_call_output", "call_id": row["id"], "output": row["output"]}
        else:
            part = {"type": "input_text" if role == "user" else "output_text", "text": row["text"]}
            item = {"type": "message", "role": role, "content": [part]}
        yield {"type": "response_item", "timestamp": row.get("at") or stamp, "payload": item,
               **({"echo_cut": True} if row.get("cut") else {})}


def import_(inst, path):
    sid, stamp = str(uuid.uuid4()), history.now()
    folder = Path(inst["home"]) / "sessions" / stamp[:10].replace("-", "/")
    filename = f"rollout-{stamp[:19].replace(':', '-')}-{sid}.jsonl"
    history.stage(inst, folder / filename, imported(path, sid, inst["_call"]["cwd"], stamp))
    return sid
