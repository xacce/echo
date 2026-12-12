"""The echo repo's own unit. Its units (core/, bundles/<b>/) are built and released by the core (spec/build.md):

- pr:before: a branch's changed unit carries a changes/ note and a changed contract a bigger api
  (`api.release_check(since=base)`).
- tests:adapters `echo`: the units' tests, run by the tree's own core (`core/src/client.py --from FOLDER test`
  --list | --run), so a slot tests its own code.
- versions:notes: the changes/ notes since the last release; versions:new-version: the commit is releasable
  (`api.release_check`). Publishing a tagged version is the owner's `echo release` (core/src/release.py)."""
import subprocess
import sys
from pathlib import Path

USAGE = "usage: local adapter list FOLDER | run FOLDER IDS REPORT"


def adapter(api, argv: list[str]) -> int:
    if not ((argv[:1] == ["list"] and len(argv) == 2) or (argv[:1] == ["run"] and len(argv) == 4)):
        print(USAGE, file=sys.stderr)
        return 2
    folder = Path(argv[1]).resolve()
    face = ["--list"] if argv[0] == "list" else ["--run", str(Path(argv[2]).resolve()), str(Path(argv[3]).resolve())]
    return subprocess.run([sys.executable, str(folder / "core" / "src" / "client.py"), "--from", str(folder), "test",
                           *face], cwd=folder, env=api.env()).returncode


def before(api, payload: dict) -> None:
    try:
        api.release_check(payload["branch"], since=payload["base"])
    except api.EchoError as e:
        raise api.Refuse(f"{e}\nadd a note: <unit dir>/changes/<name>.md, first line `bump: major|minor|patch`, "
                         "then what changed for its users")


def notes(api, payload: dict) -> list[dict]:
    return [{"id": n["path"], "title": (n["text"].splitlines() or ["-"])[0], "bump": n["bump"]}
            for n in api.release_notes(payload["ref"])]


def new_version(api, payload: dict) -> None:
    try:
        api.release_check(payload["base"])
    except api.EchoError as e:
        raise api.Refuse(str(e))
