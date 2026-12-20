"""`python _echo/client/echo.py tests-repair <command>`: the runner calls both.

  step prepare|finish   a tests-repair task's step (JSON on stdin); a prepare waiting for ARC or a slot answers
                        {"wait": why}, one refused by what a person must settle answers {"block": why}
  session               the script session of the task in ECHO_TASK_SCOPE (repair.py's doc)"""
import argparse
import json
import os
import sys

from echo_ext.tasks.store import SCOPE_ENV

from . import repair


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
