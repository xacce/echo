"""agents call / agents batch."""
import argparse
import json
import sys
from pathlib import Path

from . import run


def _parser(cmd: str) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog=f"agents {cmd}")
    if cmd == "call":
        ap.usage = ("agents call --config FILE\n"
                    "       agents call --backend BACKEND --model MODEL --prompt-file FILE [options]")
        ap.epilog = "Use --config FILE for machine selection. Use - to read the JSON call from stdin."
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
    """Run a machine-selected call or a legacy job and print its JSON result."""
    if any(v == "--config" or v.startswith("--config=") for v in argv):
        from . import client
        parser = argparse.ArgumentParser(prog="agents call")
        parser.add_argument("--config", required=True, help="machine-selected call, JSON file or - for stdin")
        a = parser.parse_args(argv)
        try:
            text = sys.stdin.read() if a.config == "-" else Path(a.config).read_text(encoding="utf-8-sig")
            result = client.invoke(json.loads(text), api, "@cli")
        except (ValueError, OSError) as e:
            raise api.EchoError(str(e))
        print(json.dumps(result))
        return result["code"]
    a = _parser("call").parse_args(argv)
    job = {"backend": a.backend, "model": a.model, "effort": a.effort, "prompt_file": a.prompt_file,
           "message": a.message, "cwd": a.cwd, "timeout": a.timeout, "log": a.log}
    try:
        r = run.call(api, job)
    except ValueError as e:
        raise api.EchoError(str(e))
    print(json.dumps(r))
    return r["code"]


def journal(api, argv):
    """Last N machine calls, or the calls of this project's task."""
    from .machine import Machine
    parser = argparse.ArgumentParser(prog="agents journal")
    parser.add_argument("--last", type=int, default=10)
    parser.add_argument("--task", type=int)
    args = parser.parse_args(argv)
    if args.last < 1:
        parser.error("--last must be positive")
    for event in Machine(api).journal(str(api.project.common_dir), args.task, args.last):
        print(json.dumps(event))


def upgrade(api, argv):
    """Upgrade the machine store once, after all old runners and clients have stopped."""
    import runpy
    import tempfile
    parser = argparse.ArgumentParser(prog="agents upgrade")
    parser.add_argument("--stopped", required=True, action="store_true",
                        help="confirm all runners and agent clients sharing ECHO_HOME have stopped")
    parser.parse_args(argv)
    root = api.machine / "state" / "agents" / "calls"
    if not (root / ".format").exists():
        api.store("calls")
        return
    try:
        legacy = runpy.run_path(str(api.unit.resource("migrate/calls/1.py")))
        exclusive = legacy["exclusive"]
        stamp = root / ".format"
        with exclusive(root / ".locks/broker.lock"), exclusive(root / ".lock"):
            version = json.loads(stamp.read_bytes())["format"]
            if version == 3:
                return
            if version not in (1, 2):
                raise ValueError(f"unsupported calls format {version}")
            if version == 1:
                legacy["up"](root)
            runpy.run_path(str(api.unit.resource("migrate/calls/2.py")))["up"](root)
            # Both upgrades are checks only. Publish the fence in one atomic step.
            with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
                tmp.write(b'{"format": 3}\n')
            try:
                Path(tmp.name).replace(stamp)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
    except (OSError, ValueError) as exc:
        raise api.EchoError(f"cannot upgrade agent calls: {exc}") from exc


def registry(api, argv):
    """Read the machine settings with schema validation and defaults in a fresh runtime."""
    from .registry import settings
    argparse.ArgumentParser(prog="agents registry").parse_args(argv)
    try:
        print(json.dumps(settings(api, allow_empty=True)))
    except (ValueError, OSError) as exc:
        raise api.EchoError(str(exc)) from exc


def status(api, argv):
    """Machine limits, occupancy and reservations, without polling."""
    from .machine import Machine
    from .registry import Registry
    from .selection import effective, now
    argparse.ArgumentParser(prog="agents status").parse_args(argv)
    machine = Machine(api)
    try:
        registry = Registry(api)
    except (ValueError, OSError) as e:
        raise api.EchoError(str(e))
    with machine.store.lock():
        state = machine.load()
        machine.prune(state, now())
        machine.save(state)
    print(json.dumps({name: {"limits": effective(state["limits"].get(name), inst, now()) or None,
                             "quota_problem": registry.quota_problem(name),
                             "provider_limits": {p: effective(record, inst, now()) or None
                                                 for p, record in state.get("providers", {}).get(name, {}).items()},
                             "max_parallel": inst["max_parallel"],
                             "active": [r for r in state["active"].values() if r["instance"] == name],
                             "reservation": state["reservations"].get(name)}
                      for name, inst in registry.instances.items()}, indent=1))


def recover(api, argv):
    """Release an unconfirmed start after the owner has checked for surviving processes."""
    from .machine import Machine, Rejected
    parser = argparse.ArgumentParser(prog="agents recover")
    parser.add_argument("call")
    args = parser.parse_args(argv)
    try:
        Machine(api).recover(args.call, api.owner_confirm)
    except (Rejected, api.Busy) as exc:
        raise api.EchoError(str(exc)) from exc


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
