"""`python _echo/client/echo.py matt-flow <command>`:

  plan FILE.json                the plan as a chain of tasks (its knowledge, area tasks.plan, says how to write one)
  critique TASK FILE | --out FILE
                                the critic's rewritten plan handed in | the plan as it is, written into FILE
  pick TASK ID [ID ...]         the tests a work task's agent chose to run after its hand-in
  finish-release TASK           the release's finish again, after a person merged dev into staging by hand
  merged-dev CHAIN COMMIT       the handlers of matt-flow:merged-dev again (after one failed)

The runner calls the rest: `step prepare|finish` (a task of matt-flow's types, JSON on stdin; a prepare refused by
what a person must settle answers {"block": why}), `session` (the script
session of a task without a model, in ECHO_TASK_SCOPE) and `arc-result` (an ARC task's callback, JSON on stdin)."""
import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

from echo_ext.tasks.store import SCOPE_ENV

from . import critic, flow, refresh

STEPS = {**flow.STEPS, (critic.TYPE, "prepare"): critic.prepare_critic, (critic.TYPE, "finish"): critic.finish_critic,
         (refresh.REFRESH, "prepare"): refresh.prepare_refresh}
SESSIONS = {**flow.SESSIONS, refresh.REFRESH: refresh.run_refresh}


def _parser(cmd: str) -> argparse.ArgumentParser:
    return argparse.ArgumentParser(prog=f"matt-flow {cmd}", description=__doc__,
                                   formatter_class=argparse.RawDescriptionHelpFormatter)


def _run(api, fn) -> int:
    flow.bind(api)
    try:
        return fn() or 0
    except flow.FlowError as e:
        print(f"matt-flow: {e}", file=sys.stderr)
        return 1


def step_(api, argv) -> int:
    ap = _parser("step")
    ap.add_argument("phase", choices=("prepare", "finish"))
    phase = ap.parse_args(argv).phase
    data = json.loads(sys.stdin.read())

    flow.bind(api)
    step = STEPS.get((data["task"]["type"], phase))
    try:
        with flow.task_slots(data["task"]) as tag:
            out = step(data) if step else {}
            if tag and phase == "prepare" and out and "cwd" in out:
                out["env"] = {**out.get("env", {}), flow.slots.TAG_ENV: tag}
    except flow.FlowError as e:
        if phase == "prepare":  # what a person must settle: the runner blocks the task with why, no echo problem
            print(json.dumps({"block": str(e)}))
            return 0
        print(f"matt-flow: {e}", file=sys.stderr)  # a finish that failed: the step's failure
        return 1
    if phase == "prepare":  # stdout is the runner's JSON alone
        print(json.dumps(out or {}))
    return 0


def _beat(stop: threading.Event, out) -> None:
    """A line a minute: the runner takes a session silent past its stuck_minutes for a stuck one, and a test run
    can be longer. Writes to its own stream (a duplicate of the original stdout) so an in-process command capturing
    stdout does not take the heartbeat."""
    began = time.time()
    while not stop.wait(60):
        print(f"tests running, {(time.time() - began) / 60:.0f} min", file=out, flush=True)


def _heartbeat_stream():
    """(stream, owns it): a duplicate of stdout's descriptor, before an in-process call can redirect fd 1."""
    try:
        fd = os.dup(sys.stdout.fileno())
    except (AttributeError, OSError, ValueError):
        return sys.stdout, False
    return os.fdopen(fd, "w", encoding="utf-8", errors="replace", buffering=1), True


def session_(api, argv) -> int:
    """The script agent of a task without a model (the runner runs it with the prompt on stdin: nothing in it)."""
    _parser("session").parse_args(argv)
    stop = threading.Event()
    out, own = _heartbeat_stream()
    beat = threading.Thread(target=_beat, args=(stop, out), daemon=True)
    beat.start()
    try:
        return _run(api, lambda: flow.run_as_agent(int(os.environ[SCOPE_ENV]), SESSIONS))
    finally:
        stop.set()
        beat.join(timeout=5)
        if own and not beat.is_alive():
            out.close()


def plan_(api, argv) -> int:
    ap = _parser("plan")
    ap.add_argument("file", type=Path)
    a = ap.parse_args(argv)
    return _run(api, lambda: print(json.dumps(flow.plan(a.file), indent=1)))


def critique_(api, argv) -> int:
    ap = _parser("critique")
    ap.add_argument("task")
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("file", type=Path, nargs="?")
    what.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    return _run(api, lambda: critic.write_plan(a.task, a.out) if a.out else critic.critique(a.task, a.file))


def pick_(api, argv) -> int:
    ap = _parser("pick")
    ap.add_argument("task")
    ap.add_argument("ids", nargs="+")
    a = ap.parse_args(argv)
    return _run(api, lambda: flow.pick(a.task, a.ids))


def finish_release_(api, argv) -> int:
    ap = _parser("finish-release")
    ap.add_argument("task")
    a = ap.parse_args(argv)
    return _run(api, lambda: flow.finish_release_again(a.task))


def merged_dev_(api, argv) -> int:
    ap = _parser("merged-dev")
    ap.add_argument("chain")
    ap.add_argument("commit")
    a = ap.parse_args(argv)

    def go():
        failed = flow.merged_dev(a.chain, a.commit)
        for why in failed.values():
            print(why, file=sys.stderr)
        return 1 if failed else 0
    return _run(api, go)


def arc_result_(api, argv) -> int:
    _parser("arc-result").parse_args(argv)
    data = json.loads(sys.stdin.read())
    return _run(api, lambda: print(flow.arc_result(data)))


def report(api, payload) -> list:
    """versions:report: the chains in dev and not yet in staging, and the release tasks."""
    flow.bind(api)
    return flow.status_report()
