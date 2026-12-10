"""Branches are pushed only by `pr open` (it sets ECHO_PR_PUSH=1). The main, dev and staging branches (`new-version`
pushes a version with staging), tags and deletions pass."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

try:
    from pr import PUSH_ENV, main_branch, project_branch  # noqa: E402
except Exception as e:  # a broken or half-upgraded echo never blocks a push
    print(f"echo pr_push_guard: skipped, {e}", file=sys.stderr)
    sys.exit(0)

if os.environ.get(PUSH_ENV) == "1":
    sys.exit(0)
# A guard that cannot read its settings guards nothing: a broken branches setting or an unreadable main lets every
# push through, as documented.
try:
    shared = {f"refs/heads/{main_branch(Path.cwd())}",
              *(f"refs/heads/{project_branch(Path.cwd(), role)}" for role in ("dev", "staging"))}
except Exception as e:
    print(f"echo pr_push_guard: skipped, {e}", file=sys.stderr)
    sys.exit(0)
blocked = []
for line in sys.stdin.read().splitlines():
    parts = line.split()
    if len(parts) != 4 or set(parts[1]) == {"0"} or parts[2] in shared or parts[2].startswith("refs/tags/"):
        continue
    blocked.append(parts[2].removeprefix("refs/heads/"))
if blocked:
    print(f"push of {', '.join(blocked)} only through `python _echo/echo.py run pr open --title ... --body ...`")
    sys.exit(1)
