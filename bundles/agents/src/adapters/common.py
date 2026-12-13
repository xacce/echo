"""Process and transcript helpers shared only by the built-in adapters."""
import json
import os
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path

from .. import run


def probe(name, env, *args):
    exe = run.find_exe(name)
    if not exe:
        return None
    result = subprocess.run([exe, *args], env={**os.environ, **env}, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=10, encoding="utf-8", errors="replace")
    return result.stdout if result.returncode == 0 else None


def launch(inst, model, call, env, extra=(), session=None, command=run.command):
    api = inst["_api"]
    kind = inst["type"]
    native = session or run.new_session(kind)
    job = {**call, **model, "backend": kind, "session": native, "resume": session}
    head, warning = run.prompt_index(api, job)
    argv, stdin = command(job, head, api)
    if extra:
        pos = len(argv) - int(argv[-1] == "-")
        argv[pos:pos] = extra
    exe = run.find_exe(argv[0])
    if not exe:
        raise FileNotFoundError(argv[0])
    base = api.env(job.get("build"))
    child = {**base, **job.get("env", {}), **env, run.JOB_ENV: run.job_kind(job),
             "ECHO_AGENT_SESSION": native or "", "ECHO_AGENT_RESUME": session or ""}
    child.pop("CLAUDE_PROJECT_DIR", None)
    child.pop(run.INDEX_ENV, None)
    if head:
        child[run.INDEX_ENV] = "prompt"
    for key in run.KEPT_ENV:
        child[key] = base[key]
    with open(call["log"], "w", encoding="utf-8") as out:
        if warning:
            print(f"[agents] context unavailable: {warning}", file=out, flush=True)
        proc = subprocess.Popen([exe, *argv[1:]], cwd=call["cwd"], env=child,
                                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                stdout=out, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                                start_new_session=os.name != "nt")
    if stdin is not None:
        threading.Thread(target=run._feed, args=(proc, stdin), daemon=True).start()
    return proc, native


def events(log):
    with open(log, encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                yield entry


def limits_for(inst, source, account, windows):
    """The tightest live window sets remaining. Only blocking windows set resets_at."""
    now = datetime.now(timezone.utc).timestamp()
    active = [(left, reset) for left, reset in windows if reset is None or reset > now]
    remaining = min((left for left, _ in active), default=None)
    blocked = [reset for left, reset in active if reset and (left == 0 or left < inst["handoff_at"])]
    reset = datetime.fromtimestamp(max(blocked), timezone.utc).isoformat() if blocked else None
    return {"remaining": remaining, "resets_at": reset, "source": source, "account": account}


def classify(inst, log, code):
    if code:
        with open(log, "rb") as stream:
            stream.seek(max(0, stream.seek(0, 2) - 16384))
            text = stream.read().decode("utf-8", "replace")
        # A normal telemetry event mentioning rate_limit is not itself a failure.
        text = "\n".join(line for line in text.splitlines() if "rate_limit_event" not in line)
        now = datetime.now(timezone.utc)
        reset = run.usage_limit(text, pause_minutes=0, now=now)
        if reset:
            return {"kind": "limit", "resets_at": reset.isoformat() if reset > now else None}
        if run.network_error(text):
            return {"kind": "network"}
    return {"kind": "other"}


def transcript(pattern, inst, session):
    return next(Path(inst["home"]).glob(pattern.format(session)), None)


def safe_point(pattern, inst, session):
    chat = transcript(pattern, inst, session)
    return chat is not None and run.running_command(chat) is None


def spend(pattern, inst, session, since, until):
    return run.spend(inst["type"], session, transcript(pattern, inst, session), since, until)


def export(inst, session):
    raise NotImplementedError("common session history is not available yet")
