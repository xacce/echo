"""The host: git and the machine's ECHO_HOME."""
import os
import subprocess
from pathlib import Path

from .errors import EchoError


def git(cwd: Path, *args: str, check: bool = True) -> str:
    try:
        r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True)
    except FileNotFoundError:
        raise EchoError("git not found")
    if check and r.returncode != 0:
        raise EchoError(f"git {' '.join(args)}: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout.decode("utf-8", "replace").strip()


def home() -> Path:
    return Path(os.environ.get("ECHO_HOME") or Path.home() / ".echo")


def common_dir(root: Path) -> Path:
    return Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir"))


def git_dir(root: Path) -> Path:
    return Path(git(root, "rev-parse", "--absolute-git-dir"))


def build_roots(common: Path, echo_home: Path) -> list[Path]:
    """Where artifacts are looked for: the machine's store, then the clone's dev builds."""
    return [echo_home / "store", common / "echo" / "build"]


def python_m(module: str) -> list[str]:
    """`python -P -m module`: the current directory never shadows echo's packages (an echo 1 checkout has echo.py)."""
    import sys
    return [sys.executable, "-P", "-m", module]
