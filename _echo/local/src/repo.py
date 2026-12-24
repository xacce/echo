"""The echo repo's own unit. Its units (core/, bundles/<b>/) are built and released by the core (spec/build.md):

- pr:before: a branch's changed unit carries a changes/ note and a changed contract a bigger api
  (`api.release_check(since=base)`).
- tests:adapters `echo`: the units' tests, run by the tree's own core (`core/src/client.py --from FOLDER test`
  --list | --run), so a slot tests its own code.
- versions:notes: the changes/ notes since the last release; versions:new-version: the commit is releasable
  (`api.release_check`).
- versions:published: the version `versions make` tagged is published by the tree's own core (`core/src/client.py
  --from FOLDER --publish VERSION COMMIT`), a tree-internal entry point consenting to exactly that version and commit
  (never through the environment, never through `echo release`), through pr's gh account. A plain `echo release` by
  hand still passes the owner's gate (core/src/release.py)."""
import os
import re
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


def _clean(text: str, *secrets: str) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def publish(api, payload: dict) -> None:
    """Publish exactly the tagged version and commit `versions make` made, with the tree's own core and pr's gh
    account. Published already is success; a failure raises with its cause and without the token."""
    from echo_ext.pr import gh
    version, commit = str(payload["version"]), str(payload["commit"])
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise api.EchoError(f"versions:published: {version!r} is not a release version X.Y.Z")
    root = Path(api.project.root).resolve()
    try:
        account = gh.env(api)
    except api.EchoError as e:
        text = str(e)
        first = text.splitlines()[0] if text else ""
        if "not logged in" in first:
            raise api.EchoError(first) from None  # keep the account error, drop raw auth output
        raise api.EchoError(_clean(text, os.environ.get("GH_TOKEN", ""))) from None
    env = api.env()
    for name in ("GH_REPO", "GITHUB_REPOSITORY"):
        env.pop(name, None)
    token = account.get("GH_TOKEN", "")
    if token:
        env["GH_TOKEN"] = token
    r = subprocess.run([sys.executable, str(root / "core" / "src" / "client.py"), "--from", str(root), "--publish",
                        version, commit], cwd=root, env=env, capture_output=True, text=True, encoding="utf-8")
    said = _clean("\n".join(x for x in (r.stdout.strip(), r.stderr.strip()) if x), token,
                  os.environ.get("GH_TOKEN", ""))
    if r.returncode != 0:
        raise api.EchoError(f"release {version} failed: {said or f'exit code {r.returncode}'}")
    if said:
        print(said)
