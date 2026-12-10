"""echo repo: its versions. `versioning` in _echo/config.json is semver with the bump from this script; the core's
`echo.py new-version` on main makes the version and fires `echo:new-version`, bound to this script.

  bump                        print the biggest bump of migrations/unreleased/ (major beats minor beats patch)
  new-version VERSION COMMIT  migrations/unreleased/ -> migrations/VERSION/, VERSION, _echo/ refreshed, commit,
                              the tag moved onto that commit, push, a GitHub release with the version's migrations
                              as its notes. Run again after a failure: a step already done is skipped.
  (no args)                   pull, then `echo.py new-version` (the old `run release`)
"""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import gh_account  # noqa: E402
from echo_lib import versions  # noqa: E402
from echo_lib.errors import EchoError  # noqa: E402

root = Path(os.environ.get("ECHO_ROOT") or Path.cwd())
ADD = ("VERSION", "migrations", "_echo", ".claude/skills/echo", ".claude/skills/echo-hints")


def git(*args: str) -> str:
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        sys.exit(f"release: git {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def echo(*args: str) -> None:
    subprocess.run([sys.executable, *args], cwd=root, check=True, stdout=subprocess.DEVNULL)


def notes(version: str) -> str:
    parts = []
    for f in sorted((root / "migrations" / version).glob("*.md")):
        bump, _, text = f.read_text(encoding="utf-8-sig").partition("\n")
        parts.append(f"## {f.stem} ({bump.partition(':')[2].strip()})\n\n{text.strip()}")
    return "\n\n".join(parts) + "\n"


def publish(tag: str, version: str) -> None:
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
    echo("_echo/echo.py", "migrations", "done")
    git("add", "-A", *[p for p in ADD if (root / p).exists()])
    if git("diff", "--cached", "--name-only"):
        git("commit", "-q", "-m", f"release {tag}")
    if git("rev-parse", f"{tag}^{{commit}}") != git("rev-parse", "HEAD"):
        git("merge-base", "--is-ancestor", tag, "HEAD")
        git("tag", "-f", tag, "HEAD")
    if versions.has_origin(root):
        git("push", "-q", "origin", git("branch", "--show-current"), f"refs/tags/{tag}")
        publish(tag, version)


def wrapper(args: list[str]) -> int:
    if versions.has_origin(root):
        git("pull", "-q", "--ff-only", "origin", git("branch", "--show-current"))
    return subprocess.run([sys.executable, "_echo/echo.py", "new-version", *args], cwd=root).returncode


if __name__ == "__main__":
    if sys.argv[1:2] == ["bump"]:
        try:
            print(versions.unreleased_bump(root))
        except EchoError as e:
            sys.exit(f"release: {e}")
    elif sys.argv[1:2] == ["new-version"] and len(sys.argv) == 4:
        new_version(sys.argv[2], sys.argv[3])
    elif sys.argv[1:2] == ["new-version"]:
        sys.exit("usage: release.py bump | new-version VERSION COMMIT | [new-version options]")
    else:
        sys.exit(wrapper(sys.argv[1:]))
