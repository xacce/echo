"""arc commands: python _echo/client/echo.py arc <command> [args].

  request --commit C (--id ID [--id ID ...] | --list) [--background] [--explicit [--budget S|auto]] [--key K]
          [--hold NAME] [--json]
                                                     queue a run; prints its number. --background: it yields to every
                                                     other request (started only when no foreground one is queued,
                                                     never preempted, one slot only). --budget: the explicit run's
                                                     wall seconds (default: the setting explicit_budget; auto: sized
                                                     by the run from its tests). --list: no tests, the run lists the
                                                     commit's tests (`arc rows N`). --key: the caller's idempotency
                                                     key: the request made with it is printed, never a second one.
                                                     --hold: who waits for its result (task:ID: that task, while it
                                                     is not finished): the retention keeps it until NAME lets go; a
                                                     request made, or returned by --key, with no hold is never
                                                     removed
  hold N NAME / release N NAME                       NAME waits for request N's result / lets go (a finished request
                                                     whose holds all let go goes once the setting retention passed)
  show N | --key K                                   a request as JSON: state, slot, background, results; --key:
                                                     the one made with that key (never makes one)
  rows N [--drop]                                    a finished listing request's rows (`tests list --json`);
                                                     --drop: they were taken, remove them
  list [--json]                                      the requests, newest first (background ones say so)
  serve                                              the ARC system (runner:services keeps it running)
  tick                                               one round of serve
  exec N                                             a request's run (serve starts it)
  step prepare|finish                                the steps of the task type arc (the runner calls them)
"""
import argparse
import os
import json
import sys
from pathlib import Path

from . import arc


def _budget(text: str):
    if text == arc.AUTO:
        return text
    try:
        return float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"seconds or {arc.AUTO}, not {text!r}") from None


def _parser(cmd: str) -> argparse.ArgumentParser:
    return argparse.ArgumentParser(prog=f"arc {cmd}", description=arc.__doc__,
                                   formatter_class=argparse.RawDescriptionHelpFormatter)


def request(api, argv) -> int:
    ap = _parser("request")
    ap.add_argument("--commit", required=True)
    ap.add_argument("--id", dest="ids", action="append", default=[])
    ap.add_argument("--list", action="store_true", help="no tests: the run lists the commit's tests (arc rows N)")
    ap.add_argument("--ids-file", help="a file of test ids, one a line (with --id)")
    ap.add_argument("--explicit", action="store_true",
                    help="fresh run; every outcome from the run's report, never assumed passed")
    ap.add_argument("--background", action="store_true",
                    help="yield to every other request: started only when no foreground one is queued")
    ap.add_argument("--budget", type=_budget,
                    help="with --explicit: the run's wall seconds, or auto: sized by the run from its tests "
                         "(default: the setting explicit_budget)")
    ap.add_argument("--key", help="an idempotency key: the request made with it is the answer, never a second one")
    ap.add_argument("--hold", help="who waits for its result (task:ID: while that task is not finished); the "
                                   "retention keeps it until `arc release N NAME`")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    ids = list(a.ids or [])
    if a.ids_file:
        try:
            ids += [line.strip() for line in Path(a.ids_file).read_text(encoding="utf-8-sig").splitlines()
                    if line.strip()]
        except OSError as e:
            raise arc.ArcError(f"--ids-file: {e}") from None
    n = arc.request(api, a.commit, ids, explicit=a.explicit, background=a.background, budget=a.budget,
                    key=a.key, listing=a.list, hold=a.hold)
    print(json.dumps(arc.load(api, n), ensure_ascii=False) if a.json else n)
    return 0


def session(api, argv):
    """The request stays the same even on a resumed session with a new prompt."""
    return show(api, [os.environ["ECHO_ARC_REQUEST"]])


def show(api, argv) -> int:
    ap = _parser("show")
    ap.add_argument("n", type=int, nargs="?")
    ap.add_argument("--key", help="the request made with this idempotency key, instead of N")
    a = ap.parse_args(argv)
    if (a.n is None) == (a.key is None):
        ap.error("give N or --key")
    req = arc.load(api, a.n) if a.key is None else arc.by_key(api, a.key)
    if req is None:
        raise arc.ArcError("no such request")
    print(json.dumps(arc.shown(api, req), indent=1, ensure_ascii=False))
    return 0


def rows(api, argv) -> int:
    ap = _parser("rows")
    ap.add_argument("n", type=int)
    ap.add_argument("--drop", action="store_true", help="the rows were taken: remove them (arc rows N is refused then)")
    a = ap.parse_args(argv)
    if a.drop:
        arc.drop_rows(api, a.n)
        print(json.dumps({"id": a.n, "dropped": True}))
        return 0
    print(json.dumps(arc.rows(api, a.n), ensure_ascii=False))
    return 0


def hold(api, argv) -> int:
    ap = _parser("hold")
    ap.add_argument("n", type=int)
    ap.add_argument("name", help="who waits (task:ID: that task, while it is not finished)")
    a = ap.parse_args(argv)
    req = arc.hold(api, a.n, a.name)
    print(json.dumps({"id": a.n, "holds": req["holds"]}))
    return 0


def release(api, argv) -> int:
    ap = _parser("release")
    ap.add_argument("n", type=int)
    ap.add_argument("name")
    a = ap.parse_args(argv)
    print(json.dumps({"id": a.n, "released": arc.release(api, a.n, a.name)}))
    return 0


def list_(api, argv) -> int:
    ap = _parser("list")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    reqs = [arc.shown(api, r) for n in reversed(arc.numbers(api)) if (r := arc.load(api, n))]
    if a.json:
        print(json.dumps(reqs, ensure_ascii=False))
        return 0
    for r in reqs:
        where = f" slot {r['slot']}" if r["slot"] else ""
        kind = "  background" if arc.is_background(r) else ""
        what = "listing" if r.get("list") else f"{len(r['tests'])} tests"
        print(f"{r['id']}  {r['state']}{where}{kind}  {r['commit'][:10]}  {what}  "
              + (arc.summary(r) if r["state"] == "done" else (r.get("waits") or "")))
    return 0


def serve(api, argv) -> int:
    _parser("serve").parse_args(argv)
    return arc.serve(api)


def tick(api, argv) -> int:
    _parser("tick").parse_args(argv)
    arc.tick(api)
    return 0


def exec_(api, argv) -> int:
    ap = _parser("exec")
    ap.add_argument("n", type=int)
    return arc.execute(api, ap.parse_args(argv).n)


def step(api, argv) -> int:
    ap = _parser("step")
    ap.add_argument("step", choices=["prepare", "finish"])
    a = ap.parse_args(argv)
    data = json.loads(sys.stdin.read())
    if a.step == "prepare":
        print(json.dumps(arc.prepare(api, data["task"]), ensure_ascii=False))
    else:
        arc.finish(api, data["task"])
    return 0
