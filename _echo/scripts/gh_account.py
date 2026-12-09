"""Which GitHub account `gh` acts as for this project.

`{"pr": {"gh_user": "NAME"}}` in _echo/config.json of the main checkout (not of a slot: a slot's branch may carry an
older config): every `gh` call, and the push of `pr open`, gets GH_TOKEN of that account (`gh auth token -u NAME`).
The account gh has active for the user is not touched. No key: gh as it is.
"""
import json
import os
import subprocess
import sys
from pathlib import Path


class GhError(Exception):
    pass


def gh() -> list[str]:
    fake = os.environ.get("ECHO_GH")  # tests: a python script standing in for gh
    return [sys.executable, fake] if fake else ["gh"]


def main_checkout(cwd: Path) -> Path:
    r = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=cwd,
                       capture_output=True, text=True, encoding="utf-8")
    common = Path(r.stdout.strip()) if r.returncode == 0 else None
    return common.parent if common is not None and common.name == ".git" else cwd


def gh_user(cwd: Path) -> str | None:
    p = main_checkout(cwd) / "_echo" / "config.json"
    if not p.exists():
        return None
    try:
        return (json.loads(p.read_text(encoding="utf-8-sig")).get("pr") or {}).get("gh_user") or None
    except ValueError as e:
        raise GhError(f"{p}: {e}")


def env(cwd: Path) -> dict:
    """The environment for gh (and for a push through gh's credentials) as the project's account."""
    user = gh_user(cwd)
    if not user:
        return dict(os.environ)
    r = subprocess.run([*gh(), "auth", "token", "-u", user], cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8")
    token = r.stdout.strip()
    if r.returncode != 0 or not token:
        raise GhError(f"gh: account {user} (pr.gh_user in _echo/config.json) is not logged in: `gh auth login`, "
                      f"then `gh auth token -u {user}` must print its token (gh 2.40+)\n{(r.stderr or r.stdout).strip()}")
    return {**os.environ, "GH_TOKEN": token}
