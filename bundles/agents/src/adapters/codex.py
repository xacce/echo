"""Codex. Ask the CLI's app-server for the current account and its ChatGPT quota."""
import json
import os
import subprocess
import threading
import time
from functools import partial

from .. import run
from . import common
from .common import classify, events, export, launch, limits_for, probe

safe_point = partial(common.safe_point, "sessions/*/*/*/rollout-*-{}.jsonl")
spend = partial(common.spend, "sessions/*/*/*/rollout-*-{}.jsonl")


def env(inst):
    return {"CODEX_HOME": inst["home"]}


def health(inst):
    return probe("codex", env(inst), "login", "status") is not None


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
                          stderr=subprocess.DEVNULL, env={**os.environ, **env(inst)}, encoding="utf-8",
                          start_new_session=os.name != "nt") as proc:
        timer = threading.Timer(15, run.kill, (proc,))
        timer.start()
        try:
            request(proc, "initialize", 0, clientInfo={"name": "echo", "title": "echo", "version": "1"})
            request(proc, "initialized")
            account = request(proc, "account/read", 1, refreshToken=False).get("account") or {}
            data = request(proc, "account/rateLimits/read", 2)
        finally:
            timer.cancel()
            proc.stdin.close()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                run.kill(proc)
    return account, data


def start(inst, model, call):
    proc, _ = launch(inst, model, call, env(inst), ("--json",))
    # A slow launch or early failure may have no thread yet. Recheck on exit in that case.
    deadline = time.monotonic() + min(5, call.get("timeout") or 5)
    while proc.poll() is None and time.monotonic() < deadline:
        sid = session_id(inst, call["log"])
        if sid:
            return proc, sid
        time.sleep(0.05)
    return proc, session_id(inst, call["log"])


def resume(inst, model, session, message):
    return launch(inst, model, dict(inst["_call"], message=message), env(inst), ("--json",), session, resume_command)


def resume_command(job, head, api):
    argv, stdin = run.command(job, head, api)
    if not job["tools"]:
        # exec resume only accepts the sandbox through a configuration override.
        index = argv.index("--sandbox")
        argv[index:index + 2] = ["-c", 'sandbox_mode="read-only"']
    return argv, stdin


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
