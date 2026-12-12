import os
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


def read(root: Path, *args: str) -> str:
    """git's output as UTF-8 (subjects and file text are git's, not the locale's), stripped; a failure raises."""
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    except FileNotFoundError:
        raise EchoError("git not found")
    if r.returncode != 0:
        raise EchoError(f"git {' '.join(args)}: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout.decode("utf-8", "replace").strip()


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
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    except FileNotFoundError:  # no git: an optional query has no answer (the callers that need it use _git)
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def inside_worktree(start: Path | None = None) -> bool:
    """Whether `start` (default: cwd) is inside a git worktree. No git is `git not found`, not "no repository"."""
    start = Path(start) if start is not None else Path.cwd()
    try:
        r = subprocess.run(["git", "-C", str(start), "rev-parse", "--is-inside-work-tree"],
                           capture_output=True, text=True)
    except FileNotFoundError:
        raise EchoError("git not found")
    return r.returncode == 0 and r.stdout.strip() == "true"


def worktree(start: Path | None = None) -> Path:
    """The checkout a command runs in: the git toplevel of `start` (default: cwd), `start` itself outside a git
    worktree. Never ECHO_ROOT: the runner starts a slot's agent with the main checkout's ECHO_ROOT, and a check run
    by hand in the slot must judge the slot (a trigger runs its scripts with their project as cwd)."""
    start = Path(start) if start is not None else Path.cwd()
    top = _quiet(start, "rev-parse", "--show-toplevel")
    return Path(top) if top else start


def same_path(a: Path, b: Path) -> bool:
    """Whether two paths name the same directory (git prints long names where a temp dir may be short)."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))


def project_root(start: Path | None = None) -> Path:
    """The project a script serves, which is not always its worktree: `--root child` inside another repository names
    child, while its git toplevel is the parent. The dispatcher's ECHO_PROJECT when it names this directory (echo.py
    and the triggers set it); else the directory itself when it is an echo project (an echo.py before ECHO_PROJECT
    still starts a script in the project's root); else the git toplevel (a direct call from a subdirectory). A stale
    ECHO_PROJECT inherited from another process is ignored: it names a directory that is not this one."""
    start = Path(start) if start is not None else Path.cwd()
    given = os.environ.get("ECHO_PROJECT")
    if given and same_path(Path(given), start):
        return Path(given).resolve()
    if (start / "_echo" / "echo.py").exists():
        return start.resolve()
    return worktree(start)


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


def branch_ref(root: Path, name: str) -> str | None:
    """origin's branch when the clone has one (what the team sees), else the local branch; None without either.
    The one place status and the bundles read "which ref is this branch"."""
    for ref, shown in ((f"refs/remotes/origin/{name}", f"origin/{name}"), (f"refs/heads/{name}", name)):
        try:
            read(root, "rev-parse", "--verify", "--quiet", ref)
            return shown
        except EchoError:
            pass
    return None


def fetch_branch(root: Path, branch: str, role: str = "dev") -> str:
    """Fetches `branch` from origin and returns `origin/BRANCH`; says what to do when origin lacks it."""
    if not _git(root, "ls-remote", "--heads", "origin", branch):
        start = f"origin/{origin_default(root) or '<the main branch>'}"
        raise EchoError(f"the {role} branch '{branch}' (`branches.{role}` in _echo/config.json) is not on origin: "
                        f"`git fetch origin && git push origin {start}:refs/heads/{branch}` creates it")
    _git(root, "fetch", "-q", "origin", branch)
    return f"origin/{branch}"
