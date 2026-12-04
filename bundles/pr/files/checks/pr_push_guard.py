"""Branches are pushed only by `pr open` (it sets ECHO_PR_PUSH=1). The main branch, tags and deletions pass."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from pr import PUSH_ENV, main_branch  # noqa: E402

if os.environ.get(PUSH_ENV) == "1":
    sys.exit(0)
main = f"refs/heads/{main_branch(Path.cwd())}"
blocked = []
for line in sys.stdin.read().splitlines():
    parts = line.split()
    if len(parts) != 4 or set(parts[1]) == {"0"} or parts[2] == main or parts[2].startswith("refs/tags/"):
        continue
    blocked.append(parts[2].removeprefix("refs/heads/"))
if blocked:
    print(f"push of {', '.join(blocked)} only through `python _echo/echo.py run pr open --title ... --body ...`")
    sys.exit(1)
