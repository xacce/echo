"""Catalog check: CLAUDE.md / AGENTS.md link to the index (private mode: the ignored CLAUDE.local.md, not checked),
no old shared file is left in `_echo/` (`layout` moves them), catalog skills are valid, no nested CLAUDE.md / AGENTS.md is left (private mode:
not checked, they are the team's). Checks the whole project; never writes."""
import sys
from pathlib import Path

ECHO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ECHO), str(ECHO / "scripts")]

from catalog_lib.migrate import catalog_problems  # noqa: E402
from echo_lib import gitinfo  # noqa: E402
from echo_lib.errors import EchoError  # noqa: E402
from echo_lib.project import Project  # noqa: E402

if not hasattr(gitinfo, "worktree"):  # a bundle newer than the core: say what to do, never a traceback
    print("echo's core is older than this bundle: `python echo.py install <project>` first, then "
          "`python _echo/echo.py bundle upgrade`")
    sys.exit(1)

try:
    # the worktree this check runs in, never a runner's ECHO_ROOT of the main checkout
    problems = catalog_problems(Project(gitinfo.worktree()))
except EchoError as e:
    problems = [str(e)]
for p in problems:
    print(p)
sys.exit(1 if problems else 0)
