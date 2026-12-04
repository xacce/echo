"""echo repo: release a version. On an up-to-date main: the biggest bump of migrations/unreleased/ gives the
new VERSION, the files move to migrations/<version>/, _echo/ is refreshed, then commit, tag v<version>, push."""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from echo_lib import versions  # noqa: E402
from echo_lib.errors import EchoError  # noqa: E402

root = Path(os.environ.get("ECHO_ROOT") or Path.cwd())


def git(*args: str) -> str:
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        sys.exit(f"release: git {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def echo(*args: str) -> None:
    subprocess.run([sys.executable, *args], cwd=root, check=True, stdout=subprocess.DEVNULL)


if git("branch", "--show-current") != "main":
    sys.exit("release: only on main")
if git("status", "--porcelain", "--untracked-files=no"):
    sys.exit("release: uncommitted changes")
remote = "origin" in git("remote").split()
if remote:
    git("pull", "-q", "--ff-only", "origin", "main")
try:
    new, files = versions.release(root)
except EchoError as e:
    sys.exit(f"release: {e}")
echo("echo.py", "install", ".")
echo("_echo/echo.py", "migrations", "done")
git("add", "-A", "VERSION", "migrations", "_echo", ".claude/skills/echo", ".claude/skills/echo-hints")
git("commit", "-q", "-m", f"release v{new}")
git("tag", f"v{new}")
if remote:
    git("push", "-q", "origin", "main", f"v{new}")
print(f"released v{new}: {', '.join(files)}")
