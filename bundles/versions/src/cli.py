"""`python _echo/client/echo.py versions <command>`:

  status [--json] [-v]          where work stands: in work, done and not in dev, in dev and not in a version, and
                                what holds it (units report through versions:report); -v adds the units' links
  next [--bump B]               the project's next version (semver: --bump, else a patch when versions:notes names anything)
  make [--bump B]               make it on the staging branch: versions:new-version, tag, push, versions:published
  publish VERSION COMMIT        versions:published again (after a failed publish or a push by hand)

`next` and `make` exit with 3 when there is nothing to release."""
import argparse
import json
import sys

from . import status, versions


def _parser(cmd: str) -> argparse.ArgumentParser:
    return argparse.ArgumentParser(prog=f"versions {cmd}", description=__doc__,
                                   formatter_class=argparse.RawDescriptionHelpFormatter)


def status_(api, argv) -> int:
    ap = _parser("status")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    data = status.collect(api)
    print(json.dumps(data, ensure_ascii=False, indent=1) if a.json else "\n".join(status.render(data, a.verbose)))
    return 0


def _bump(cmd: str, argv) -> str | None:
    ap = _parser(cmd)
    ap.add_argument("--bump", choices=versions.BUMPS, help="semver: the bump (default: a patch when versions:notes names anything; a minor or a major only this way)")
    return ap.parse_args(argv).bump


def next_(api, argv) -> int:
    bump = _bump("next", argv)
    try:
        print(versions.next_version(api, bump))
    except versions.NothingToRelease as e:
        print(e, file=sys.stderr)
        return versions.NOTHING_EXIT
    return 0


def make_(api, argv) -> int:
    bump = _bump("make", argv)
    try:
        version, commit = versions.make(api, bump)
    except versions.NothingToRelease as e:
        print(e, file=sys.stderr)
        return versions.NOTHING_EXIT
    print(f"v{version} at {commit[:12]}")
    return 0


def publish_(api, argv) -> int:
    ap = _parser("publish")
    ap.add_argument("version")
    ap.add_argument("commit")
    a = ap.parse_args(argv)
    versions.publish(api, a.version, a.commit)
    print(f"v{a.version} published")
    return 0
