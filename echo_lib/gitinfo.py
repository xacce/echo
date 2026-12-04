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
