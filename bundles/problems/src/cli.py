"""problems add | list | close | send; the rule every agent gets at the start of its session."""
import argparse
import json
import os
import sys

from . import problems

RULE = ("echo itself failed (its runner, a pipeline step, a skill, a default; not the project's own code): record it "
        "as echo's, never work around it silently: `python _echo/client/echo.py problems add \"what failed, the "
        "command, the output\" --source S --echo` (no secrets, paths or project data in the text); never send records "
        "on your own, only the owner sends them.")


def context(api, payload) -> str:
    return RULE


def _parse(cmd: str, argv, build) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog=f"problems {cmd}")
    build(ap)
    return ap.parse_args(argv)


def add(api, argv) -> int:
    def b(ap):
        ap.add_argument("text")
        ap.add_argument("--source", default="")
        ap.add_argument("--task", type=int)
        ap.add_argument("--echo", action="store_true", help="echo itself failed, not the project's code")
        ap.add_argument("--kind", help="what failed, the same for every occurrence: the title of its report")
        ap.add_argument("--json", action="store_true")
    a = _parse("add", argv, b)
    pid = problems.add(api, a.text, a.source or "cli", a.task, a.echo, a.kind)
    print(json.dumps({"id": pid}) if a.json else pid)
    return 0 if pid else 1


def list_(api, argv) -> int:
    def b(ap):
        ap.add_argument("--all", action="store_true", help="closed ones too")
        ap.add_argument("--echo", action="store_true", help="only echo's problems")
        ap.add_argument("--json", action="store_true")
    a = _parse("list", argv, b)
    rows = problems.items(api, a.all, a.echo)
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    for r in rows:
        task = f" #{r['task']}" if r["task"] else ""
        marks = (" echo" if r["echo"] else "") + (" sent" if r["sent"] else "") + (" closed" if r["closed"] else "")
        print(f"{r['id']} {r['time']} [{r['source']}{task}]{marks} {r['text']}")
    print(f"{len(rows)} problem{'s' * (len(rows) != 1)}")
    return 0


def close(api, argv) -> int:
    def b(ap):
        ap.add_argument("ids", nargs="*", type=int)
        ap.add_argument("--all", action="store_true")
        ap.add_argument("--json", action="store_true")
    a = _parse("close", argv, b)
    if not a.ids and not a.all:
        raise api.EchoError("close: give ids or --all")
    n = problems.close(api, None if a.all else a.ids)
    print(json.dumps({"closed": n}) if a.json else f"{n} closed")
    return 0


def at_terminal() -> bool:
    """stdin is a person's terminal (not a pipe, not the null device: on Windows `isatty` says yes to NUL)."""
    if not sys.stdin or not sys.stdin.isatty():
        return False
    if os.name != "nt":
        return True
    import ctypes
    import msvcrt
    try:
        return bool(ctypes.windll.kernel32.GetConsoleMode(msvcrt.get_osfhandle(sys.stdin.fileno()),
                                                          ctypes.byref(ctypes.c_uint32())))
    except (OSError, ValueError):
        return False


def send(api, argv) -> int:
    """Echo's open problems not sent yet, one report each on echo's repository via gh (a comment on an open issue with
    the same title, else a new issue). Without --yes it only shows the reports: nothing leaves this machine until the
    owner says so; `--yes 3,5` sends exactly the ids the owner read, from a terminal or with ECHO_OWNER=1."""
    def b(ap):
        ap.add_argument("--repo", help="OWNER/NAME of echo's repository (default: the setting echo_repo)")
        ap.add_argument("--yes", metavar="IDS", help="the ids the owner read in the preview, comma separated")
    a = _parse("send", argv, b)
    try:
        ids = None if a.yes is None else [int(x) for x in a.yes.replace(" ", "").split(",") if x]
    except ValueError:
        raise api.EchoError("send --yes: ids like 3,5, the ones the preview printed")
    if ids is not None and not at_terminal() and os.environ.get("ECHO_OWNER") != "1":
        print("refused, nothing sent: --yes is the owner's. Run it in a terminal; an agent the owner told to send sets "
              "ECHO_OWNER=1 for the command")
        return 1
    n, text = problems.send(api, a.repo or api.settings["echo_repo"], ids)
    print(text)
    return 1 if n < 0 else 0
