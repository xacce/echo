"""echo repo: its versions. echo's config: `versioning` semver, the bump from this script.

`release.py`: release, on the staging branch: pull, then `echo.py version make` (core) as the project's GitHub
  account (pr.gh_user), so the core's push and this script's `gh` act as it. Nothing to release: exit 3. The pull
  is the only step core does not do; the branch and dirty checks before it only keep the pull from running on a
  wrong or dirty branch (core checks both again).
`release.py bump` (versioning.bump): the biggest bump of migrations/unreleased/ (major beats minor beats patch);
  nothing when it is empty.
`release.py new-version VERSION BASE` (echo:new-version): migrations/unreleased/ -> migrations/<VERSION>/, VERSION,
  _echo/ refreshed, one commit. The core then tags that commit and pushes.
`release.py published VERSION COMMIT` (echo:version-published): with origin, a GitHub release v<VERSION> with the
  version's migrations as notes.
"""
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import gh_account  # noqa: E402
from echo_lib import gitinfo, versions  # noqa: E402
from echo_lib.errors import EchoError  # noqa: E402
from echo_lib.project import Project  # noqa: E402

if not hasattr(gitinfo, "worktree"):  # the core and this script ship together: say so, never a traceback
    print("echo's core is older than this script: `python echo.py install <project>` first, then "
          "`python _echo/echo.py bundle upgrade`", file=sys.stderr)
    raise SystemExit(1)

root = gitinfo.worktree()  # the checkout this script releases, never a caller's ECHO_ROOT


def git(*args: str) -> str:
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        sys.exit(f"release: git {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def echo(*args: str) -> None:
    r = subprocess.run([sys.executable, *args], cwd=root, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        sys.exit(f"release: {' '.join(args)}: {(r.stderr or r.stdout).strip() or f'exit code {r.returncode}'}")


def notes(version: str) -> str:
    parts = []
    for f in sorted((root / "migrations" / version).glob("*.md")):
        text = f.read_text(encoding="utf-8-sig").partition("\n")[2].strip()
        parts.append(f"### {f.stem}\n\n{text or 'Nothing to do.'}")
    return "Migrations (apply with `python _echo/echo.py migrations`):\n\n" + "\n\n".join(parts) + "\n"


def bump() -> None:
    try:
        print(versions.unreleased_bump(root) or "")
    except EchoError as e:
        sys.exit(f"release: {e}")


def new_version(version: str) -> None:
    try:
        new, files = versions.release(root, version)
    except EchoError as e:
        sys.exit(f"release: {e}")
    echo("echo.py", "install", ".")
    echo("_echo/echo.py", "migrations", "done")
    paths = ("VERSION", "migrations", "_echo", ".claude/skills/echo", ".claude/skills/echo-hints")
    git("add", "-A", *[p for p in paths if (root / p).exists()])
    git("commit", "-q", "-m", f"release v{new}")
    print(f"v{new}: {', '.join(files)}")


def published(version: str) -> None:
    if "origin" not in git("remote").split():
        return
    try:
        env = gh_account.env(root)
    except gh_account.GhError as e:
        sys.exit(f"release: {e}")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "notes.md"
        path.write_text(notes(version), encoding="utf-8")
        r = subprocess.run([*gh_account.gh(), "release", "create", f"v{version}", "--verify-tag", "--title",
                            f"v{version}", "--notes-file", str(path)], cwd=root, capture_output=True, text=True,
                           encoding="utf-8", env=env)
    if r.returncode != 0:
        sys.exit(f"release: gh release create v{version}: {(r.stderr or r.stdout).strip()}")
    print(f"GitHub release v{version}: {r.stdout.strip()}")


def release() -> None:
    try:
        staging = Project(root).branch("staging")
        env = gh_account.env(root)
    except (EchoError, gh_account.GhError) as e:
        sys.exit(f"release: {e}")
    if git("branch", "--show-current") != staging:
        sys.exit(f"release: only on the staging branch {staging}")
    if git("status", "--porcelain", "--untracked-files=no"):
        sys.exit("release: uncommitted changes")
    if "origin" in git("remote").split():
        git("pull", "-q", "--ff-only", "origin", staging)
    sys.exit(subprocess.run([sys.executable, "_echo/echo.py", "version", "make"], cwd=root, env=env).returncode)


if __name__ == "__main__":
    cmd, *rest = sys.argv[1:] or ["release"]
    if cmd == "bump" and not rest:
        bump()
    elif cmd == "new-version" and len(rest) == 2:
        new_version(rest[0])
    elif cmd == "published" and len(rest) == 2:
        published(rest[0])
    elif cmd == "release" and not rest:
        release()
    else:
        sys.exit("usage: release.py [bump | new-version VERSION BASE | published VERSION COMMIT]")
