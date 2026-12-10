"""echo repo: its versions. `versioning` in _echo/config.json is semver with the bump from this script; the core's
`echo.py new-version` on main makes the version, fires `echo:new-version`, pushes main and the tag, then fires
`echo:version-published`; both are bound to this script. The core pushes; this script never does. Each step may
run again after a failure (the core's rerun fires every subscriber): a step already done is skipped.

  bump                          print the biggest bump of migrations/unreleased/ (major beats minor beats patch)
  new-version VERSION COMMIT    migrations/unreleased/ -> migrations/VERSION/, VERSION, _echo/ refreshed, commit,
                                the tag moved onto that commit
  publish VERSION COMMIT        a GitHub release of vVERSION with the version's migrations as its notes
  (no args)                     on the staging branch only: pull, then `echo.py new-version` (the old `run release`)
"""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import gh_account  # noqa: E402
from echo_lib import versions  # noqa: E402
from echo_lib.errors import EchoError  # noqa: E402
from echo_lib.project import Project  # noqa: E402

root = Path(os.environ.get("ECHO_ROOT") or Path.cwd())
ADD = ("VERSION", "migrations", "_echo", ".claude/skills/echo", ".claude/skills/echo-hints")
HEADINGS = {"major": "Changes that need you", "minor": "New", "patch": "Fixes"}


def git(*args: str) -> str:
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        sys.exit(f"release: git {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def echo(*args: str) -> None:
    subprocess.run([sys.executable, *args], cwd=root, check=True, stdout=subprocess.DEVNULL)


def notes(version: str) -> str:
    """The version's migrations by their bump, biggest first; file names (task ids, branches) stay out."""
    by_bump = {b: [] for b in HEADINGS}
    for f in sorted((root / "migrations" / version).glob("*.md")):
        bump, _, text = f.read_text(encoding="utf-8-sig").partition("\n")
        by_bump.setdefault(bump.partition(":")[2].strip(), []).append(text.strip())
    return "\n\n".join(f"## {HEADINGS.get(b, b)}\n\n" + "\n\n".join(texts) for b, texts in by_bump.items() if texts) + "\n"


def publish(version: str) -> None:
    tag = f"v{version}"
    if not versions.has_origin(root):
        return
    try:
        env = gh_account.env(root)
    except gh_account.GhError as e:
        sys.exit(f"release: {e}")
    if subprocess.run([*gh_account.gh(), "release", "view", tag], cwd=root, capture_output=True,
                      env=env).returncode == 0:
        return
    r = subprocess.run([*gh_account.gh(), "release", "create", tag, "--verify-tag", "--title", tag, "--notes-file", "-"],
                       cwd=root, input=notes(version), capture_output=True, text=True, encoding="utf-8", env=env)
    if r.returncode != 0:
        sys.exit(f"release: gh release create {tag}: {(r.stderr or r.stdout).strip()}")


def new_version(version: str, commit: str) -> None:
    tag = f"v{version}"
    git("merge-base", "--is-ancestor", commit, "HEAD")
    if versions.read_version(root / "VERSION") != version:
        try:
            versions.release(root, version)
        except EchoError as e:
            sys.exit(f"release: {e}")
    echo("echo.py", "install", ".")
    if versions.migrated(Project(root)) != version:  # `done` journals an event: a rerun would commit again
        echo("_echo/echo.py", "migrations", "done")
    git("add", "-A", *[p for p in ADD if (root / p).exists()])
    if git("diff", "--cached", "--name-only"):
        git("commit", "-q", "-m", f"release {tag}")
    if git("rev-parse", f"{tag}^{{commit}}") != git("rev-parse", "HEAD"):
        if versions.has_origin(root) and git("ls-remote", "--tags", "origin", f"refs/tags/{tag}"):
            sys.exit(f"release: {tag} is on origin already: it is released, not moved onto HEAD")
        git("merge-base", "--is-ancestor", tag, "HEAD")
        git("tag", "-f", tag, "HEAD")


def wrapper(args: list[str]) -> int:
    try:
        staging = versions.staging_here(Project(root))
    except EchoError as e:
        sys.exit(f"release: {e}")
    if versions.has_origin(root):
        git("pull", "-q", "--ff-only", "origin", staging)
    return subprocess.run([sys.executable, "_echo/echo.py", "new-version", *args], cwd=root).returncode


if __name__ == "__main__":
    cmd, rest = sys.argv[1:2], sys.argv[2:]
    if cmd == ["bump"] and not rest:
        try:
            print(versions.unreleased_bump(root))
        except EchoError as e:
            sys.exit(f"release: {e}")
    elif cmd == ["new-version"] and len(rest) == 2:
        new_version(*rest)
    elif cmd == ["publish"] and len(rest) == 2:
        publish(rest[0])
    elif cmd and cmd[0] in ("bump", "new-version", "publish"):
        sys.exit("usage: release.py bump | new-version VERSION COMMIT | publish VERSION COMMIT | [new-version options]")
    else:
        sys.exit(wrapper(sys.argv[1:]))
