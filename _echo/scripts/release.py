"""echo repo: its versions. echo's config: `versioning` semver, the bump from this script.

`release.py`: release, on an up-to-date staging branch: `echo.py version make` (core) tags the next version and fires
  echo:new-version, which runs this script's `new-version`.
`release.py bump`: the biggest bump of migrations/unreleased/ (major beats minor beats patch); nothing when empty.
`release.py new-version VERSION COMMIT` (echo:new-version): migrations/unreleased/ -> migrations/<VERSION>/, VERSION,
  _echo/ refreshed, commit, the tag v<VERSION> moved to that commit; with origin: push, then a GitHub release with
  the version's migrations as notes.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import gh_account  # noqa: E402
from echo_lib import versions  # noqa: E402
from echo_lib.errors import EchoError  # noqa: E402
from echo_lib.project import Project  # noqa: E402

root = Path(os.environ.get("ECHO_ROOT") or Path.cwd())


def git(*args: str, env: dict | None = None) -> str:
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", env=env)
    if r.returncode != 0:
        sys.exit(f"release: git {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def echo(*args: str) -> None:
    subprocess.run([sys.executable, *args], cwd=root, check=True, stdout=subprocess.DEVNULL)


def notes(version: str) -> str:
    parts = []
    for f in sorted((root / "migrations" / version).glob("*.md")):
        text = f.read_text(encoding="utf-8-sig").split("\n", 1)[1].strip()
        parts.append(f"### {f.stem}\n\n{text}")
    return "Migrations (apply with `python _echo/echo.py migrations`):\n\n" + "\n\n".join(parts) + "\n"


def bump() -> None:
    try:
        print(versions.unreleased_bump(root) or "")
    except EchoError as e:
        sys.exit(f"release: {e}")


def new_version(version: str, commit: str) -> None:
    if git("rev-parse", "HEAD") != commit:
        sys.exit(f"release: HEAD is not {commit}")
    try:
        new, files = versions.release(root, version)
        staging = Project(root).branch("staging")
    except EchoError as e:
        sys.exit(f"release: {e}")
    echo("echo.py", "install", ".")
    echo("_echo/echo.py", "migrations", "done")
    paths = ("VERSION", "migrations", "_echo", ".claude/skills/echo", ".claude/skills/echo-hints")
    git("add", "-A", *[p for p in paths if (root / p).exists()])
    git("commit", "-q", "-m", f"release v{new}")
    git("tag", "-f", f"v{new}")
    print(f"released v{new}: {', '.join(files)}")
    if "origin" not in git("remote").split():
        return
    try:
        env = gh_account.env(root)
    except gh_account.GhError as e:
        sys.exit(f"release: {e}")
    git("push", "-q", "origin", staging, f"refs/tags/v{new}", env=env)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "notes.md"
        path.write_text(notes(new), encoding="utf-8")
        r = subprocess.run([*gh_account.gh(), "release", "create", f"v{new}", "--verify-tag", "--title", f"v{new}",
                            "--notes-file", str(path)], cwd=root, capture_output=True, text=True, encoding="utf-8",
                           env=env)
    if r.returncode != 0:
        sys.exit(f"release: v{new} is pushed, the GitHub release failed (rerun `gh release create v{new} "
                 f"--verify-tag --notes-file ...`): {(r.stderr or r.stdout).strip()}")
    print(f"GitHub release v{new}: {r.stdout.strip()}")


def release() -> None:
    try:
        staging = Project(root).branch("staging")
    except EchoError as e:
        sys.exit(f"release: {e}")
    if git("branch", "--show-current") != staging:
        sys.exit(f"release: only on the staging branch {staging}")
    if git("status", "--porcelain", "--untracked-files=no"):
        sys.exit("release: uncommitted changes")
    if "origin" in git("remote").split():
        git("pull", "-q", "--ff-only", "origin", staging)
    sys.exit(subprocess.run([sys.executable, "_echo/echo.py", "version", "make"], cwd=root).returncode)


if __name__ == "__main__":
    cmd, *rest = sys.argv[1:] or ["release"]
    if cmd == "bump" and not rest:
        bump()
    elif cmd == "new-version" and len(rest) == 2:
        new_version(*rest)
    elif cmd == "release" and not rest:
        release()
    else:
        sys.exit("usage: release.py [bump | new-version VERSION COMMIT]")
