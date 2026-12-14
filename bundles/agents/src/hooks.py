"""Execute potentially blocking adapter hooks in a supervised child of the call."""
import json
import sys
import tempfile
import time
from pathlib import Path

from . import adapters, process


def context(inst):
    return {k: v for k, v in inst.items() if not k.startswith("_") or k in
            ("_call", "_account", "_baseline", "_handler", "_output_chars", "_history_dir", "_stage_dir")}


def worker(api, argv):
    method, = argv
    if method not in ("safe_point", "notify", "export", "import_", "migrate"):
        raise ValueError("unknown agent hook")
    request = json.load(sys.stdin)
    inst, args = request["instance"], request["args"]
    inst.update(_api=api, _spawn=process.spawn)
    skipped = 0

    def invalid():
        nonlocal skipped
        skipped += 1

    inst["_invalid"] = invalid
    try:
        fn = getattr(adapters.load(inst), method)
        if method == "migrate":
            source, sid = args
            source.update(_api=api, _spawn=process.spawn)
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
    payload = json.dumps({"instance": context(inst), "args": args})
    seconds = min(60, deadline - time.monotonic()) if deadline is not None else 60
    if seconds <= 0:
        raise TimeoutError(method)
    with tempfile.TemporaryFile() as output:
        child = process.spawn(process.guarded(argv, seconds), api.project.root, output, api.env(), payload)
        code = child.wait()
        if code == process.TIMEOUT_CODE or (deadline is not None and time.monotonic() >= deadline):
            raise TimeoutError(method)
        if code:
            raise RuntimeError("agent hook failed")
        output.seek(0)
        reply = json.load(output)
    if "error" in reply:
        raise RuntimeError(reply["error"])
    return reply
