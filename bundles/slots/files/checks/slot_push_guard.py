"""A push from a slot goes only through `slots pr` (it sets ECHO_SLOTS_PUSH). Pushes outside slots pass."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from slots import PUSH_ENV, Repo, SlotError  # noqa: E402

try:
    n = Repo(Path.cwd()).current()
except SlotError:
    sys.exit(0)
if os.environ.get(PUSH_ENV) != "1":
    print(f"push from slot {n} only through `python _echo/echo.py run slots pr --title ... --body ...`")
    sys.exit(1)
