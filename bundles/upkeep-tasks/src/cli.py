"""Submit a pick with start FILE.json (entries and validators), read result SCAN, or check WORK after fixes."""
import argparse
import json
import os
import sys
import threading
from pathlib import Path

from echo.api import EchoError
from echo_ext.matt_flow import flow
from echo_ext.slots import slots
from echo_ext.tasks.store import SCOPE_ENV, Store, TaskError

from . import upkeep


def start(api, argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", help="UTF-8 JSON file, or - for stdin")
    parser.add_argument("--key")
    parser.add_argument("--expected-commit", help="skip the scan if selected files differ from this commit")
    args = parser.parse_args(argv)
    try:
        pick = json.loads(sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8-sig"))
        if not isinstance(pick, dict):
            raise EchoError("expected an object with entries and validators")
        expected = pick.get("expected_commit", args.expected_commit)
        if args.expected_commit is not None and expected != args.expected_commit:
            raise EchoError("conflicting expected commits")
        tid = upkeep.start(api, pick.get("entries"), pick.get("validators"), key=args.key, expected_commit=expected)
    except (ValueError, OSError, flow.FlowError) as e:
        raise EchoError(str(e)) from None
    print(json.dumps({"id": tid}))
    return 0


def task_id(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("id", type=int)
    return parser.parse_args(argv).id


def result(api, argv):
    try:
        print(json.dumps(upkeep.result(api, task_id(argv)), ensure_ascii=False))
    except TaskError as e:
        raise EchoError(str(e)) from None
    return 0


def check(api, argv):
    tid = task_id(argv)
    flow.bind(api.of("matt-flow"))
    try:
        with Store(api, readonly=True) as store:
            work = store.get(tid)
        if work["type"] != upkeep.FIX or work["status"] != "work":
            raise EchoError(f"#{tid} is not active upkeep work")
        source = flow.tasks("show", str(work["fields"]["scan"]))["fields"]
        why = upkeep.verify(api, work, source)
    except (TaskError, flow.FlowError) as e:
        raise EchoError(str(e)) from None
    if why:
        print(why, file=sys.stderr)
        return 10
    print(work["fields"]["verified"]["report"])
    return 0


def step(api, argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["prepare", "finish"])
    phase = parser.parse_args(argv).phase
    flow.bind(api.of("matt-flow"))
    data = json.load(sys.stdin)
    task = data["task"]
    with flow.task_slots(task):
        if phase == "finish":
            if task["type"] == upkeep.FIX:
                upkeep.finish(api, data)
            return 0
        try:
            out = upkeep.prepare(task) if task["type"] == upkeep.SCAN else flow.prepare_work(data)
            if "cwd" in out:
                out["env"] = {**out.get("env", {}), slots.TAG_ENV: upkeep.TAG}
        except (flow.FlowError, EchoError) as e:
            out = {"block": str(e)}
    print(json.dumps(out))
    return 0


def session(api, argv):
    argparse.ArgumentParser().parse_args(argv)
    flow.bind(api.of("matt-flow"))
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(60):
            print("Checking upkeep entries", flush=True)

    def scan(tid):
        try:
            upkeep.scan(api, tid)
        except EchoError as e:
            raise flow.FlowError(str(e)) from None

    beat = threading.Thread(target=heartbeat, daemon=True)
    beat.start()
    try:
        flow.run_as_agent(int(os.environ[SCOPE_ENV]), {upkeep.SCAN: scan})
    finally:
        stop.set()
        beat.join()
    return 0
