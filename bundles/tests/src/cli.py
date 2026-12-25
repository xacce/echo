"""The tests unit's commands: `python _echo/client/echo.py tests <command>` (the engine's docstring says them all)."""
import argparse
import math
import os
import sys
from pathlib import Path

from echo_ext.tasks.store import SCOPE_ENV

from . import engine


def ids_file(path: str) -> list[str]:
    """The ids in FILE, one a line (blank lines skipped): for a selection too long for a command line."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except OSError as e:
        raise argparse.ArgumentTypeError(f"--ids-file: {e}") from None
    return [line.strip() for line in text.splitlines() if line.strip()]


def _selection(s: argparse.ArgumentParser) -> None:
    s.add_argument("--tag", action="append", default=[])
    s.add_argument("--not", dest="nots", action="append", default=[])
    s.add_argument("--task", action="store_true")
    s.add_argument("--id", dest="ids", action="append", default=None)
    s.add_argument("--ids-file", help="a file of test ids, one a line (with --id)")
    s.add_argument("--allow-missing", action="store_true",
                   help="ids not listed are left out instead of an error (run reports them missing)")
    s.add_argument("--own", action="store_true",
                   help="named ids count as the task's own tests for speed selection (first run not hidden)")
    s.add_argument("--unmeasured", action="store_true")
    s.add_argument("--no-marked", action="store_true",
                   help="leave out every test marked red, even one named with --id")
    s.add_argument("--base", help="where the branch's own changes start (a PR's base); default: the dev branch")


def _budget(text: str):
    """--budget: a finite number of seconds over 0, or `auto` (engine.AUTO)."""
    if text == engine.AUTO:
        return engine.AUTO
    try:
        v = float(text)
    except ValueError:
        v = None
    if v is None or not math.isfinite(v) or v <= 0:
        raise argparse.ArgumentTypeError(f"a finite number of seconds over 0 or {engine.AUTO}, not {text!r}")
    return v


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tests", description=engine.__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("list", "groups", "run", "check"):
        s = sub.add_parser(name)
        _selection(s)
        if name == "groups":
            s.add_argument("--all", action="store_true")
        if name == "list":
            s.add_argument("--json", action="store_true")
            s.add_argument("--branch")
        if name == "run":
            s.add_argument("--force", action="store_true")
            s.add_argument("--budget", type=_budget, help="seconds, or auto: sized by the selected tests")
            s.add_argument("--fill", action="store_true")
            s.add_argument("--skip-id", dest="skips", action="append", default=[],
                           help="leave this test out of the selection and the filler's pool")
            s.add_argument("--report", help="write the selected tests' results as JSON {ID: {result, seconds}}")
            s.add_argument("--parallel", type=int,
                           help="the most slots the run borrows, at most the setting (0: none); default: the setting")
    s = sub.add_parser("merged")
    s.add_argument("branch")
    s.add_argument("--into", required=True)
    s.add_argument("--conflicts", action="store_true")
    s.add_argument("--no-decay", action="store_true")
    s = sub.add_parser("lint")
    s.add_argument("--staged", action="store_true")
    sub.add_parser("adapter", help="run the adapter's `list` and one `run`; says what breaks the contract").add_argument(
        "name", help="an adapter's name, as tests:adapters gives it")
    s = sub.add_parser("owners", help="the owner catalog: read it (no ACTION), base, record, bind, migrate")
    s.add_argument("action", nargs="?", choices=("base", "record", "bind", "migrate"))
    s.add_argument("--task", type=int)
    s.add_argument("--chain", help="the chain's branch: the base of a record, and the branch of a record from before "
                                   "roots (--root reads records with roots)")
    s.add_argument("--root", dest="roots", type=int, action="append", default=[],
                   help="the root of a chain the tests were made in (read)")
    s.add_argument("--area", dest="areas", action="append", default=[])
    s.add_argument("--id", dest="ids", action="append", default=[])
    s.add_argument("--ids-file", help="a file of test ids, one a line (with --id)")
    s.add_argument("--base", help="where the branch's own changes start; default: the task's chain branches, else the "
                                  "dev branch")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("perma", help="the perma red tests: list (no ACTION), add, clear")
    s.add_argument("action", nargs="?", choices=("add", "clear"))
    s.add_argument("ids", nargs="*")
    s.add_argument("--ids-file", help="a file of test ids, one a line (with the positional ids)")
    s.add_argument("--why")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("red", help="the tests marked red on purpose: list (no ACTION), add, clear")
    s.add_argument("action", nargs="?", choices=("add", "clear"))
    s.add_argument("ids", nargs="*")
    s.add_argument("--ids-file", help="a file of test ids, one a line (with the positional ids)")
    s.add_argument("--why")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("flaky", help="the flaky tests: list (no ACTION), add")
    s.add_argument("action", nargs="?", choices=("add",))
    s.add_argument("ids", nargs="*")
    s.add_argument("--ids-file", help="a file of test ids, one a line (with the positional ids)")
    s.add_argument("--passed", help="the commit where it passed")
    s.add_argument("--red", help="the commit where it was red, when the source knows it")
    s.add_argument("--source", help="who found it flaky")
    s.add_argument("--json", action="store_true")
    return p


def main(api, argv: list[str]) -> int:
    p = parser()
    args = p.parse_args(argv)
    if getattr(args, "ids_file", None) is not None:
        try:
            args.ids = [*(args.ids or []), *ids_file(args.ids_file)]
        except argparse.ArgumentTypeError as e:
            p.error(str(e))
    if args.cmd == "owners" and args.action in ("record", "bind") and args.task is None:
        p.error(f"owners {args.action} needs --task: the task the tests belong to")
    if args.cmd == "owners" and args.action == "bind" and not args.ids:
        p.error("owners bind needs --id: the tests to bind")
    if args.cmd == "perma" and args.action and not args.ids:
        p.error(f"perma {args.action} needs the ids")
    if args.cmd == "perma" and args.action == "add" and not args.why:
        p.error("perma add needs --why: where the test failed and why it is no one's now")
    if args.cmd == "red" and args.action and not args.ids:
        p.error(f"red {args.action} needs the ids")
    if args.cmd == "red" and args.action == "add" and not args.why:
        p.error("red add needs --why: what the test proves and which work makes it green")
    if args.cmd == "flaky" and args.action and not args.ids:
        p.error("flaky add needs the ids")
    if args.cmd == "flaky" and args.action and not (args.passed and args.source):
        p.error("flaky add needs --passed (the commit where it passed) and --source (who found it flaky)")
    if args.cmd == "run" and args.parallel is not None and args.parallel < 0:
        p.error("--parallel is 0 or more: the most slots the run borrows")
    if args.cmd == "run" and os.environ.get(SCOPE_ENV) and (not args.ids or args.fill or args.tag or args.nots
                                                            or args.task or args.unmeasured):
        p.error("in a task's session `run` takes only the tests you fix, by --id (the workflow runs the rest after "
                "you hand in): `run --id ID [--id ID ...]`")
    if args.cmd == "run" and args.fill and args.budget is None:
        p.error("--fill needs --budget: the filler fills the time the budget has left")
    if args.cmd == "run" and args.report and args.fill:
        p.error("--report cannot be combined with --fill: the filler's tests are not the selection")
    engine.bind(api)
    engine.BASE_REF = getattr(args, "base", None)
    try:
        return run(args, argv)
    except engine.TestsError as e:
        print(f"tests: {e}", file=sys.stderr)
        return 1


def run(args, argv: list[str]) -> int:
    e = engine
    if args.cmd == "merged":
        return e.cmd_merged(args.branch, args.into, args.conflicts, args.no_decay)
    if args.cmd == "adapter":
        return e.cmd_adapter_check(args.name)
    if args.cmd == "owners" and args.action == "migrate":
        return e.cmd_owners_migrate()
    if args.cmd == "perma" and args.action == "clear":
        return e.cmd_perma(None, args.action, args.ids, None, False)
    if args.cmd == "red":
        return e.cmd_red(e.discover() if args.action != "clear" else None, args.action, args.ids, args.why, args.json)
    if args.cmd == "flaky":
        return e.cmd_flaky(e.discover() if args.action else None, args.ids, args.passed, args.red, args.source,
                           args.json)
    if args.cmd in ("perma", "owners", "lint"):
        tests = e.discover()
        if args.cmd == "perma":
            return e.cmd_perma(tests, args.action, args.ids, args.why, args.json)
        if args.cmd == "lint":
            return e.cmd_lint(tests, args.staged)
        if args.action == "bind":
            return e.cmd_owners_bind(tests, args.task, args.chain, args.ids)
        if args.action == "record":
            return e.cmd_owners_record(tests, args.task, args.chain, args.areas)
        if args.action == "base":
            return e.cmd_owners_base(tests)
        return e.cmd_owners(tests, args.task, args.chain, args.areas, args.json, roots=args.roots)
    c = e.chosen(args.cmd, args.tag, args.nots, args.task, args.ids, args.unmeasured,
                 allow_missing=args.allow_missing, own=args.own, no_marked=args.no_marked)
    if args.cmd == "list":
        return e.cmd_list(c.tests, c.runs, args.json, args.branch)
    if args.cmd == "groups":
        return e.cmd_groups(c.tests, c.runs, args.all)
    if args.cmd == "run":
        skips = set(args.skips)
        todo = [t for t in c.tests if t.id not in skips]
        return e.cmd_run(todo, c.runs, args.force, args.budget,
                         e.filler_pool(c.everything, todo, c.perma | set(e.marked_red()) | skips, by_speed=e.deep())
                         if args.fill else None,
                         missing_ids=c.missing, report=args.report, parallel=args.parallel)
    return e.cmd_check(c.tests, c.runs, argv[1:])


def _command(name: str):
    def command(api, argv) -> int:
        return main(api, [name, *argv])
    command.__name__ = f"{name}_"
    return command


list_ = _command("list")
groups_ = _command("groups")
run_ = _command("run")
check_ = _command("check")
lint_ = _command("lint")
merged_ = _command("merged")
adapter_ = _command("adapter")
owners_ = _command("owners")
perma_ = _command("perma")
red_ = _command("red")
flaky_ = _command("flaky")
