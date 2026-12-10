"""Core check: every area and tag has a description, the echo migrations are applied. Checks the whole project;
never writes."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from echo_lib import changes, gitinfo, versions  # noqa: E402
from echo_lib.errors import EchoError  # noqa: E402
from echo_lib.project import Project  # noqa: E402

try:
    project = Project(gitinfo.worktree())  # the worktree this check runs in, never a runner's ECHO_ROOT
    problems = changes.problems(project) + versions.problems(project)
except EchoError as e:
    problems = [str(e)]
for p in problems:
    print(p)
sys.exit(1 if problems else 0)
