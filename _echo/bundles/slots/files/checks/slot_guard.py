"""A commit inside a slot needs the slot reserved and on its task branch. Commits outside slots pass."""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from slots import Repo, SlotError  # noqa: E402

try:
    repo = Repo(Path.cwd())
    n = repo.current()
except SlotError:
    sys.exit(0)
try:
    h = repo.holder(n)
except SlotError as e:
    print(f"slot {n}: {e}; `run slots release --slot {n} --force` recovers it, then reserve it")
    sys.exit(1)
if h is None:
    print(f"slot {n} is not reserved: run `python _echo/echo.py run slots reserve <task>` first")
    sys.exit(1)
branch = subprocess.run(["git", "branch", "--show-current"], capture_output=True, text=True).stdout.strip()
if branch != h["branch"]:
    print(f"slot {n} is reserved for {h['branch']}, but the commit is on {branch or 'a detached HEAD'}")
    sys.exit(1)
