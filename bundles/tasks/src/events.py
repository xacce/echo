"""What happens to a task, told through the points of tasks (unit.json): `created`, `changed`, `finding`, `moved` and
`handed-in` are call points (observers: a handler's failure is a warning, never a refusal), `before-move` is a veto
point (a refusal or a failure refuses the move). Shared by the tasks commands and the units that move tasks (the
runner).

Handlers see every task: the task run's scope (ECHO_TASK_SCOPE, ECHO_TASK_RUN) is lifted while they run. Only the
variables dropped are put back after: refilling the whole environment would drop, on Windows, a variable set to the
empty string (an agent's GIT_CONFIG_VALUE_0), and git after it in this process dies."""
import os
import sys
from contextlib import contextmanager

from .store import RUN_ENV, SCOPE_ENV, Store, TaskError


@contextmanager
def _unscoped():
    saved = {k: os.environ.pop(k) for k in (SCOPE_ENV, RUN_ENV) if k in os.environ}
    try:
        yield
    finally:
        os.environ.update(saved)


def fire(store: Store, point: str, payload: dict) -> list[str]:
    """Calls every handler of the call point `tasks:<point>`; returns their failures as lines."""
    with _unscoped():
        try:
            store.api.point(f"tasks:{point}").call(payload)
        except Exception as e:  # an observer: what failed is said, the change stands
            return [f"tasks:{point}: {e}"]
    return []


def warn(errors: list[str]) -> None:
    for e in errors:
        print(f"warning: {e}", file=sys.stderr)


def check_move(store: Store, tid: int, old: str, new: str) -> list[str]:
    """The refusals of `tasks:before-move` for this move (every handler runs); a failing handler refuses too."""
    with _unscoped():
        try:
            store.api.point("tasks:before-move").veto({"id": tid, "from": old, "to": new})
        except store.api.Refused as e:
            return [f"{cid}: {reason}" for cid, reason in e.reasons]
        except Exception as e:
            return [f"tasks:before-move: {e}"]
    return []


def move(store: Store, tid: int, status: str, reason: str = "", judged: bool = False) -> str:
    """Moves a task through the points: a refusal of `tasks:before-move` refuses the move. Returns the old status.
    The agent of the task's run moving it to done hands it in (`Store.hand_in`): `before-move` judges it as the
    move to done; it stays in work, so `moved` is told when the runner moves it after its finish. `handed-in` then
    tells the task's work context (a unit keeping something of the task for later records it there).
    judged: `before-move` passed this move already (the hand-in the runner settles): it is not asked again."""
    old = store.check_move(tid, status)
    errors = [] if judged else check_move(store, tid, old, status)
    if errors:
        raise TaskError(f"#{tid}: move refused:\n" + "\n".join(errors))
    if store.hands_in(tid, status):
        old = store.hand_in(tid, reason)
        try:
            context = store.work_context(tid)
        except Exception as e:  # a context that cannot be built (a broken field): said; the hand-in stands
            warn([f"tasks:handed-in: {e}"])
            return old
        warn(fire(store, "handed-in", context))
        return old
    store.move(tid, status, reason)
    warn(fire(store, "moved", {"id": tid, "from": old, "to": status}))
    return old
