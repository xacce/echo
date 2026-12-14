"""Execute potentially blocking adapter hooks in a supervised child of the call."""
import json
import os
import subprocess
import sys
import time
from functools import partial
from pathlib import Path

from . import adapters, process


def context(inst):
    return {k: v for k, v in inst.items() if not k.startswith("_") or k in
            ("_call", "_account", "_baseline", "_handler", "_output_chars", "_history_dir", "_stage_dir")}


def inspect(adapter, inst, sid, log, code, since=None, until=None):
    """Use the same CLI evidence at a poll and after a fast exit."""
    result = {}
    if hasattr(adapter, "session_id"):
        result["native"] = adapter.session_id(inst, log)
        sid = sid or result["native"]
    if sid and hasattr(adapter, "opened"):
        result["opened"] = adapter.opened(inst, sid, log) is True
    if hasattr(adapter, "observed_limits"):
        result["observed"] = adapter.observed_limits(inst, log)
    if code is not None:
        result["outcome"] = adapter.classify(inst, log, code)
        if sid and since and result.get("native", sid) == sid:
            try:
                result["spend"] = adapter.spend(inst, sid, since, until)
            except (Exception, SystemExit) as exc:
                result["spend"] = {"error": type(exc).__name__}
    return result


def worker(api, argv):
    method, = argv
    if method not in ("safe_point", "notify", "export", "import_", "migrate", "launch", "inspect", "report", "reply"):
        raise ValueError("unknown agent hook")
    request = json.load(sys.stdin)
    inst, args = request["instance"], request["args"]
    inst.update(_api=api, _spawn=partial(process.spawn, contained=True))
    if method == "launch":
        return launch_worker(inst, *args)
    if method in ("inspect", "report"):
        adapter = adapters.load(inst)
        result = inspect(adapter, inst, *args)
        if method == "report" and args[2] == 0 and inst["_call"]["job"] == "tool":
            outcome = result["outcome"]
            if outcome == "other" or (isinstance(outcome, dict) and outcome.get("kind") == "other"
                                      and not outcome.get("failed")):
                # Read the answer in this same bounded process, without losing
                # classification if the adapter cannot supply a reply.
                try:
                    result["reply"] = adapter.reply(inst, args[1])
                except (Exception, SystemExit) as exc:
                    result["reply_error"] = type(exc).__name__
        print(json.dumps({"value": result}))
        return
    skipped = 0

    def invalid():
        nonlocal skipped
        skipped += 1

    inst["_invalid"] = invalid
    try:
        fn = getattr(adapters.load(inst), method)
        if method == "migrate":
            source, sid = args
            source.update(_api=api, _spawn=inst["_spawn"])
            value = fn(source, inst, sid)
        else:
            value = fn(inst, *args)
        if isinstance(value, Path):
            value = str(value)
        print(json.dumps({"value": value, "skipped": skipped, "publication": inst.get("_publication")}))
    except (Exception, SystemExit) as exc:
        print(json.dumps({"error": type(exc).__name__}))


def run(inst, method, *args, deadline=None):
    """The guard kills descendants even if the Python hook never returns or the caller dies."""
    api = inst["_api"]
    argv = api.command("agents", "hook", [method])
    payload = {"instance": context(inst), "args": args}
    reply = process.guarded_json(api, argv, payload, 60, deadline)
    if "error" in reply:
        raise RuntimeError(reply["error"])
    return reply


def invoke(adapter, inst, model, session):
    job = inst["_call"]
    if session:
        return adapter.resume(inst, model, session, job.get("message") or "")
    return adapter.start(inst, model, job)


def launch_worker(inst, model, session, ready):
    """Stay in the client's process group or Windows job until the CLI exits."""
    Path(ready).with_suffix(".host").write_text(str(os.getpid()), encoding="ascii")
    adapter = adapters.load(inst)
    events = []
    inst.update(_started=lambda proc: None,
                _event=lambda name, **fields: events.append([name, fields]))
    proc, native = invoke(adapter, inst, model, session)
    temp = Path(ready).with_suffix(".tmp")
    temp.write_text(json.dumps({"native": native, "events": events}), encoding="utf-8")
    temp.replace(ready)
    return proc.wait()


def launch(inst, model, session, ready, deadline, on_timeout=None):
    """Bound even the time before an adapter returns its first Popen."""
    api = inst["_api"]
    payload = {"instance": context(inst), "args": [model, session, str(ready)]}
    argv = api.command("agents", "hook", ["launch"])
    proc = process.spawn(argv, api.project.root, subprocess.DEVNULL, api.env(), json.dumps(payload), inst["_started"])
    try:
        while not ready.exists():
            if time.monotonic() >= deadline:
                if on_timeout:
                    on_timeout(proc, ready.with_suffix(".host"))
                raise TimeoutError("agent launch timed out")
            if proc.poll() is not None and not ready.exists():
                raise RuntimeError("adapter did not launch")
            time.sleep(.01)
        result = json.loads(ready.read_bytes())
        for event, fields in result["events"]:
            inst["_event"](event, **fields)
        return proc, result["native"]
    except BaseException:
        process.stop(proc)
        raise
    finally:
        ready.with_suffix(".host").unlink(missing_ok=True)
        ready.unlink(missing_ok=True)
        ready.with_suffix(".tmp").unlink(missing_ok=True)
