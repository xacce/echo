"""Codex. Ask the CLI's app-server for the current account and its ChatGPT quota."""
import json
import os
import subprocess
import threading
import time
from functools import partial

from .. import process, run
from . import common
from .common import events, export, launch, limits_for, probe

PATTERN = "sessions/*/*/*/rollout-*-{}.jsonl"
spend = partial(common.spend, PATTERN)


def env(inst):
    return common.environment(inst, {"CODEX_HOME": inst["home"]}, prefixes=("CODEX_", "OPENAI_"))


def health(inst):
    if probe(inst, env(inst), "login", "status") is None:
        return False
    # Read identity on every check, request quota on this connection only when needed.
    inst["_limits"] = read_limits(inst)
    return True


def request(proc, method, seq=None, **params):
    data = {"method": method, "params": params}
    if seq is not None:
        data["id"] = seq
    print(json.dumps(data), file=proc.stdin, flush=True)
    if seq is not None:
        for line in proc.stdout:
            response = json.loads(line)
            if response.get("id") == seq:
                return response.get("result") or {}
        raise EOFError("codex app-server closed the connection")


def limits(inst):
    return inst["_limits"] if "_limits" in inst else read_limits(inst)


def read_limits(inst):
    exe = run.find_exe("codex")
    if not exe:
        return None
    try:
        account, data = account_limits(exe, inst)
    except (OSError, EOFError, ValueError):
        # A CLI without the app-server protocol can still run an authenticated exec.
        return None
    rates = data.get("rateLimits") or (data.get("rateLimitsByLimitId") or {}).get("codex") or {}
    windows = []
    for key in ("primary", "secondary"):
        window = rates.get(key) or {}
        if window.get("usedPercent") is not None:
            windows.append(((100 - window["usedPercent"]) / 100, window.get("resetsAt")))
    return limits_for(inst, "codex account/rateLimits/read", account.get("email"), windows)


def account_limits(exe, inst):
    with subprocess.Popen([exe, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=env(inst), cwd=inst.get("_call", {}).get("cwd"), encoding="utf-8",
                          start_new_session=os.name != "nt") as proc:
        timer = threading.Timer(15, process.stop, (proc,))
        timer.start()
        try:
            request(proc, "initialize", 0, clientInfo={"name": "echo", "title": "echo", "version": "1"})
            request(proc, "initialized")
            account = request(proc, "account/read", 1, refreshToken=False).get("account") or {}
            inst["_account"] = account.get("email")
            due = inst.get("_poll_due")
            data = request(proc, "account/rateLimits/read", 2) if due is None or due() else {}
        finally:
            timer.cancel()
            proc.stdin.close()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.stop(proc)
    return account, data


def start(inst, model, call, session=None):
    argv = ["codex", "exec"] + (["resume", session] if session else [])
    provider, _, local = model["model"].partition("/")
    if provider in ("ollama", "lmstudio") and local:
        argv += ["--oss", "--local-provider", provider, "-m", local]
    else:
        argv += ["-m", model["model"]]
    argv += ["--skip-git-repo-check", "--json"]
    if call["tools"]:
        argv += ["--dangerously-bypass-approvals-and-sandbox"]
    else:
        argv += ["-c", 'sandbox_mode="read-only"'] if session else ["--sandbox", "read-only"]
    if model.get("effort"):
        argv += ["-c", "model_reasoning_effort=" + model["effort"]]
    text = common.prompt(inst, call, session, include_context=True)
    proc, _ = launch(inst, call, env(inst), argv + ["-"], text, session, session)
    if session:
        return proc, session
    # A slow launch or early failure may have no thread yet. Recheck on exit in that case.
    deadline = time.monotonic() + min(5, call.get("timeout") or 5)
    while proc.poll() is None and time.monotonic() < deadline:
        sid = session_id(inst, call["log"])
        if sid:
            return proc, sid
        time.sleep(0.05)
    return proc, session_id(inst, call["log"])


def resume(inst, model, session, message):
    return start(inst, model, dict(inst["_call"], message=message), session)


def classify(inst, log, code):
    def error_of(event):
        if event.get("type") in ("error", "turn.failed"):
            return event.get("error") or event.get("message") or "request failed"
        if event.get("type") == "turn.completed" and not code:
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


def reply(inst, log):
    answer = ""
    for event in events(log):
        item = event.get("item") or {}
        if event.get("type") == "item.completed" and item.get("type") == "agent_message":
            answer = item.get("text", "")
    return answer
