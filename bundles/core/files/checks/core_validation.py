"""Core check: _echo/index.md matches the base, CLAUDE.md / AGENTS.md (private mode: CLAUDE.local.md) link to it,
every area and tag has a description, no nested CLAUDE.md / AGENTS.md is left (private mode: not checked, they are
the team's). Checks the whole project; never writes."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from echo_lib.errors import EchoError  # noqa: E402
from echo_lib.migrate import core_problems  # noqa: E402
from echo_lib.project import Project  # noqa: E402

try:
    problems = core_problems(Project(Path(os.environ.get("ECHO_ROOT") or Path.cwd())))
except EchoError as e:
    problems = [str(e)]
for p in problems:
    print(p)
sys.exit(1 if problems else 0)
