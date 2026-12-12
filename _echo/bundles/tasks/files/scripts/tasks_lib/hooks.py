"""The `echo:task-*` triggers, shared by the `tasks` commands and other bundles' scripts (the runner)."""
import os
import sys
from pathlib import Path

from .store import RUN_ENV, SCOPE_ENV, Store, TaskError


def fire(root: Path, trigger: str, tid: int, **env) -> list[str]:
    """Runs the scripts bound to `trigger` in the checkout `root`; returns their errors. They see every task.
    Only the variables it sets or drops are put back after: refilling the whole environment would drop, on Windows,
    a variable set to the empty string (an agent's GIT_CONFIG_VALUE_0), and git after it in this process dies."""
    from echo_lib import triggers
    from echo_lib.project import Project
    sets = {"ECHO_TASK_ID": str(tid), **{k: str(v) for k, v in env.items()}}
    saved = {k: os.environ.get(k) for k in (*sets, SCOPE_ENV, RUN_ENV)}
    os.environ.pop(SCOPE_ENV, None)
    os.environ.pop(RUN_ENV, None)
    os.environ.update(sets)
    try:
        return triggers.run(Project(root), trigger, [])
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def warn(errors: list[str]) -> None:
    for e in errors:
        print(f"warning: {e}", file=sys.stderr)


def move(store: Store, root: Path, tid: int, status: str, reason: str = "", judged: bool = False) -> str:
    """Moves a task with its triggers: a failing `echo:task-pre-move` refuses the move. Returns the old status.
    The agent of the task's run moving it to done hands it in (`Store.hand_in`): the pre-move triggers judge it as
    the move to done; it stays in work, so `echo:task-moved` fires when the runner moves it after its finish.
    judged: the pre-move triggers passed this move already (the hand-in the runner settles): they do not run again."""
    old = store.check_move(tid, status)
    env = {"ECHO_TASK_FROM": old, "ECHO_TASK_TO": status}
    errors = [] if judged else fire(root, "echo:task-pre-move", tid, **env)
    if errors:
        raise TaskError(f"#{tid}: move refused:\n" + "\n".join(errors))
    if store.hands_in(tid, status):
        return store.hand_in(tid, reason)
    store.move(tid, status, reason)
    warn(fire(root, "echo:task-moved", tid, **env))
    return old
