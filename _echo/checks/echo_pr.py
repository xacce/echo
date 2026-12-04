"""echo repo, echo:pre-pr: a PR that changes what echo ships adds a migration; a changed bundle has a new
version; released migrations and VERSION change only on release."""
import json
import os
import subprocess
import sys
from pathlib import Path

SHIPPED = ("echo.py", "echo_lib/", "bundles/", "skills/")
UNRELEASED = "migrations/unreleased/"
base = os.environ["ECHO_PR_BASE"]


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8").stdout


changed = git("diff", "--name-only", f"{base}...HEAD").split()
added = git("diff", "--name-only", "--diff-filter=A", f"{base}...HEAD").split()
problems = []

shipped = [f for f in changed if f.startswith(SHIPPED)]
if shipped and not any(f.startswith(UNRELEASED) for f in added):
    more = f" and {len(shipped) - 3} more" if len(shipped) > 3 else ""
    problems.append(f"this PR changes what echo ships ({', '.join(shipped[:3])}{more}) and adds no migration. "
                    "How to write one: `python _echo/echo.py prompt --tag migration`; add it, commit, run `pr open` again.")

for name in sorted({f.split("/")[1] for f in changed if f.startswith("bundles/") and f.count("/") >= 2}):
    meta = Path("bundles") / name / "bundle.json"
    if not meta.exists():
        continue
    before = git("show", f"{base}:bundles/{name}/bundle.json")
    if before and json.loads(before)["version"] == json.loads(meta.read_text(encoding="utf-8"))["version"]:
        problems.append(f"bundle {name} changed, its version is still {json.loads(before)['version']}: "
                        f"bump `version` in bundles/{name}/bundle.json")

frozen = [f for f in changed if f.startswith("migrations/") and not f.startswith(UNRELEASED)]
if frozen:
    problems.append(f"released migrations change only on release: {', '.join(frozen)}")
if "VERSION" in changed and git("show", f"{base}:VERSION"):
    problems.append("VERSION changes only on release (`python _echo/echo.py run release`)")
for p in problems:
    print(p)
sys.exit(1 if problems else 0)
