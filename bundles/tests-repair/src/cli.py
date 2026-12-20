"""`python _echo/client/echo.py tests-repair <command>`.

  step prepare|finish   a tests-repair task's step (JSON on stdin); a prepare waiting for ARC or a slot answers
                        {"wait": why}, one refused by what a person must settle answers {"block": why}
  session               the script session of the task in ECHO_TASK_SCOPE (repair.py's doc)
  serve                 the test sweep (sweep.py's doc), a runner service (runner:services keeps it running); does
                        nothing while the setting sweep is off
  sweep [--json]        the current sweep: its commit, tests ran of all, reds and unrun so far, the ARC request it
                        waits for or its retry; and the last sweep with the task it made and what became of it"""
import argparse
import json
import os
import sys

from echo_ext.tasks.store import SCOPE_ENV

from . import repair, sweep


def _parser(cmd: str) -> argparse.ArgumentParser:
    return argparse.ArgumentParser(prog=f"tests-repair {cmd}", description=__doc__,
                                   formatter_class=argparse.RawDescriptionHelpFormatter)


def step_(api, argv) -> int:
    ap = _parser("step")
    ap.add_argument("phase", choices=("prepare", "finish"))
    phase = ap.parse_args(argv).phase
    data = json.loads(sys.stdin.read())
    if phase == "finish":
        return 0  # nothing: the session does it all
    repair.bind(api)
    try:
        out = repair.prepare(data)
    except repair.flow.FlowError as e:  # what a person must settle: the runner blocks the task with why
        out = {"block": str(e)}
    print(json.dumps(out))  # stdout is the runner's JSON alone
    return 0


def session_(api, argv) -> int:
    _parser("session").parse_args(argv)
    repair.bind(api)
    repair.flow.run_as_agent(int(os.environ[SCOPE_ENV]), {repair.TYPE: repair.run})
    return 0


def serve(api, argv) -> int:
    _parser("serve").parse_args(argv)
    repair.bind(api)
    return sweep.serve(api)


def sweep_(api, argv) -> int:
    ap = _parser("sweep")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    repair.bind(api)
    v = sweep.view(api)
    print(json.dumps(v, ensure_ascii=False) if a.json else sweep.text(v))
    return 0
