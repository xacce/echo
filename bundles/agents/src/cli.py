"""agents call / agents batch."""
import argparse
import json
from pathlib import Path

from . import run


def _parser(cmd: str) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog=f"agents {cmd}")
    if cmd == "call":
        ap.add_argument("--backend", required=True, choices=run.BACKENDS)
        ap.add_argument("--model", required=True, help="the model; script: a unit command, `<unit> <command> [arg ...]`")
        ap.add_argument("--effort")
        ap.add_argument("--prompt-file", required=True)
        ap.add_argument("--message", default="")
        ap.add_argument("--cwd")
        ap.add_argument("--timeout", type=float)
        ap.add_argument("--log")
    else:
        ap.add_argument("jobs", help="a JSON file: a list of jobs")
        ap.add_argument("--parallel", type=int, default=4)
        ap.add_argument("--check-clean", metavar="DIR", help="fail when the agents changed this git worktree")
    return ap


def call(api, argv) -> int:
    """Run one agent; prints {"id", "code", "seconds", "log"}; exit code = the agent's."""
    a = _parser("call").parse_args(argv)
    job = {"backend": a.backend, "model": a.model, "effort": a.effort, "prompt_file": a.prompt_file,
           "message": a.message, "cwd": a.cwd, "timeout": a.timeout, "log": a.log}
    try:
        r = run.call(api, job)
    except ValueError as e:
        raise api.EchoError(str(e))
    print(json.dumps(r))
    return r["code"]


def batch(api, argv) -> int:
    """Run a JSON list of jobs in parallel; prints their results."""
    a = _parser("batch").parse_args(argv)
    try:
        results, left = run.batch(api, json.loads(Path(a.jobs).read_text(encoding="utf-8")), a.parallel,
                                  a.check_clean)
    except ValueError as e:
        raise api.EchoError(str(e))
    print(json.dumps(results, indent=1))
    if left:
        raise api.EchoError("agents changed the working tree:\n" + "\n".join(left))
    return 0
