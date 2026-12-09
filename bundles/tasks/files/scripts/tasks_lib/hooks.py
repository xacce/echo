"""The `echo:task-*` triggers, shared by the `tasks` commands and other bundles' scripts (the runner)."""
import os
import sys
from pathlib import Path

from .store import SCOPE_ENV, Store, TaskError


def fire(root: Path, trigger: str, tid: int, **env) -> list[str]:
    """Runs the scripts bound to `trigger` in the checkout `root`; returns their errors. They see every task."""
    from echo_lib import triggers
    from echo_lib.project import Project
    saved = dict(os.environ)
    os.environ.pop(SCOPE_ENV, None)
    os.environ.update({"ECHO_TASK_ID": str(tid), **{k: str(v) for k, v in env.items()}})
    try:
        return triggers.run(Project(root), trigger, [])
    finally:
        os.environ.clear()
        os.environ.update(saved)


def warn(errors: list[str]) -> None:
    for e in errors:
        print(f"warning: {e}", file=sys.stderr)


def move(store: Store, root: Path, tid: int, status: str, reason: str = "", force: bool = False) -> str:
    """Moves a task with its triggers: a failing `echo:task-pre-move` refuses the move. `force` skips the workflow's
    allowed moves (closing a backlog item). Returns the old status."""
    old = store.check_move(tid, status, force)
    env = {"ECHO_TASK_FROM": old, "ECHO_TASK_TO": status}
    errors = fire(root, "echo:task-pre-move", tid, **env)
    if errors:
        raise TaskError(f"#{tid}: move refused:\n" + "\n".join(errors))
    store.move(tid, status, reason, force)
    warn(fire(root, "echo:task-moved", tid, **env))
    return old
