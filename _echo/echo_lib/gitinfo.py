import subprocess
from pathlib import Path

from .errors import EchoError


def _git(root: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    except FileNotFoundError:
        raise EchoError("git not found")
    if r.returncode != 0:
        raise EchoError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip()


def git(root: Path, *args: str) -> str:
    """`git -C ROOT ARGS`, its stdout stripped; a failure is an EchoError with git's message."""
    return _git(root, *args)


def head_sha(root: Path) -> str:
    return verify_sha(root, "HEAD")


def head_sha_or_none(root: Path) -> str | None:
    """HEAD for the journal; None in a repository without commits yet."""
    try:
        return head_sha(root)
    except EchoError as e:
        if str(e) == "commit not found: HEAD":
            return None
        raise


def verify_sha(root: Path, sha: str) -> str:
    try:
        return _git(root, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}")
    except EchoError:
        raise EchoError(f"commit not found: {sha}")


def uncommitted_files(root: Path) -> list[str]:
    """Changed and untracked files outside `_echo/`, as git paths."""
    try:
        r = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "-z", "-uall"], capture_output=True)
    except FileNotFoundError:
        raise EchoError("git not found")
    if r.returncode != 0:
        raise EchoError(f"git status: {r.stderr.decode('utf-8', 'replace').strip()}")
    entries = r.stdout.decode("utf-8").split("\0")
    files, i = [], 0
    while i < len(entries):
        e = entries[i]
        i += 1
        if len(e) < 4:
            continue
        files.append(e[3:])
        if e[0] in "RC":
            i += 1  # rename/copy: the next entry is the source path
    return sorted(f for f in files if not f.startswith("_echo/"))


def _quiet(root: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def origin_default(root: Path) -> str:
    """The branch origin's HEAD points at; empty when there is no such ref."""
    head = _quiet(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return head.split("/", 1)[1] if head else ""


def main_branch(root: Path) -> str:
    """The repo's default branch: origin's HEAD, else `main` / `master` when it exists, else the checked out one."""
    if origin_default(root):
        return origin_default(root)
    for name in ("main", "master"):
        if _quiet(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"):
            return name
    return _quiet(root, "branch", "--show-current")


def remote_ref(root: Path, branch: str, what: str | None = None) -> str:
    """Fetches `refs/heads/BRANCH` from origin into `origin/BRANCH` and returns it; says what to do when origin lacks it.
    An explicit refspec is the only fetch that creates `origin/BRANCH` in a single-branch clone. `what` names the
    branch in errors (`the base branch 'x'`)."""
    what = what or f"the branch '{branch}'"
    try:
        r = subprocess.run(["git", "-C", str(root), "ls-remote", "--heads", "origin", branch],
                           capture_output=True, text=True)
    except FileNotFoundError:
        raise EchoError("git not found")
    if r.returncode != 0:  # offline, logged out, no such remote: pushing is the wrong fix
        raise EchoError(f"cannot read origin while looking for {what}: {(r.stderr or r.stdout).strip()}")
    if not r.stdout.strip():
        start = f"origin/{origin_default(root) or '<the main branch>'}"
        raise EchoError(f"{what} is not on origin: "
                        f"`git fetch origin && git push origin {start}:refs/heads/{branch}` creates it")
    r = subprocess.run(["git", "-C", str(root), "fetch", "-q", "origin",
                        f"+refs/heads/{branch}:refs/remotes/origin/{branch}"], capture_output=True, text=True)
    if r.returncode != 0:
        raise EchoError(f"cannot fetch {what} from origin: {(r.stderr or r.stdout).strip()}")
    return f"origin/{branch}"


def fetch_branch(root: Path, branch: str, role: str = "dev") -> str:
    """`remote_ref` of the project's `dev`/`staging` branch; the error names the setting."""
    return remote_ref(root, branch, f"the {role} branch '{branch}' (`branches.{role}` in _echo/config.json)")
