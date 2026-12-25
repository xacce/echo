"""`python _echo/client/echo.py slots <command>`:

  init                         make the missing slots, detached at the dev branch, and prepare them
  status                       each slot: its tags, who holds it, whether it is prepared (an unprepared one: its
                               last refusal and when `reserve` tries it again)
  prepare [--slot N]           slots:created again on free slots, at once (after a new contribution to it, or a fix
                               of what refused it); `reserve` waits out the pause of a refused one
  reserve TASK [--branch B] [--base BASE] [--tag T]
                               a free slot of the tag, branch B (default task/TASK) from the dev branch (or BASE); a B
                               on origin (without origin: a local one) is continued. `pr start` does this.
  reserve TASK --detach COMMIT [--tag T]
                               a free slot made and prepared already, at COMMIT without a branch (borrowed for a
                               while: a test run's parallel slots)
  release [--slot N] [--force] [--expect-task T --expect-branch B]
                               free a slot without a PR; the branch stays. --expect-*: only that reservation (another
                               is left, exit code 3)

Count and tags are settings of slots (`configure` in _echo/local/unit.json)."""
import argparse

from . import slots as s_


def _parser(cmd: str) -> argparse.ArgumentParser:
    return argparse.ArgumentParser(prog=f"slots {cmd}", description=__doc__,
                                   formatter_class=argparse.RawDescriptionHelpFormatter)


def init(api, argv) -> int:
    _parser("init").parse_args(argv)
    s_.init(s_.Slots(api))
    return 0


def status(api, argv) -> int:
    _parser("status").parse_args(argv)
    s_.status(s_.Slots(api))
    return 0


def prepare(api, argv) -> int:
    ap = _parser("prepare")
    ap.add_argument("--slot", type=int)
    s_.prepare(s_.Slots(api), ap.parse_args(argv).slot)
    return 0


def reserve(api, argv) -> int:
    ap = _parser("reserve")
    ap.add_argument("task")
    ap.add_argument("--branch")
    ap.add_argument("--base")
    ap.add_argument("--detach", metavar="COMMIT")
    ap.add_argument("--tag")
    a = ap.parse_args(argv)
    s_.reserve(s_.Slots(api), a.task, a.branch, a.base, a.detach, a.tag)
    return 0


def release(api, argv) -> int:
    ap = _parser("release")
    ap.add_argument("--slot", type=int)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--expect-task")
    ap.add_argument("--expect-branch")
    a = ap.parse_args(argv)
    if (a.expect_task is None) != (a.expect_branch is None):
        raise api.EchoError("give both --expect-task and --expect-branch, or neither")
    s = s_.Slots(api)
    expect = (a.expect_task, a.expect_branch) if a.expect_task is not None else None
    return s_.release(s, a.slot or s.current(), a.force, expect=expect)
