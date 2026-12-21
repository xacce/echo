"""What the runner is doing, read only, for other units: `tasks:live` (the status view's runs and waits) and
`slots:note` (a slot held by a suspended chain).

The state is the runner's ledger in the tasks store (tasks' `runs` module): nothing is created or written, a clone
whose store was never made answers "nothing runs". Only current facts are returned: a `waiting` event from before
this runner started (a restart revives nothing; the runner's event id boundary, not its second-precision time, tells
them apart), or one about a usage limit that has reset since, is not a reason now."""
import json
import re

from echo_ext.tasks.runs import Runs, ago
from echo_ext.tasks.store import Store

TASK_ID = re.compile(r"^t?(\d+)$")  # a slot reserved for "t138" or "138" is held for task 138


def _minutes(since) -> int:
    age = ago(since)
    return int(max(0.0, age) // 60) if age != float("inf") else 0


def read(runs: Runs, ids: list[int] | None) -> dict:
    """{alive, runs, waiting, limits, pending_finishes}: `ids` the tasks to look at (None: all).

    runs: task -> {agent, model, minutes, finish}, every session and every running finish (minutes since it
    started; of two runs of one task, the newest); a session that ended and whose finish runs is reported once, as
    the finish. waiting: task -> the reason the runner last gave for not starting it, only while it is alive, from
    this runner's start on, and not past a usage limit it named. limits: task -> free_at, the unexpired ones.
    pending_finishes: task -> the reason (possibly "") its finish waits to start; not a running process, its task's
    finish is not concluded whatever the task's status."""
    row = runs.row()
    out = {"alive": runs.alive(), "runs": {}, "waiting": {}, "limits": runs.waits(), "pending_finishes": {}}
    if ids is not None and not ids:
        return out
    for r in runs.in_flight(ids):
        finish = r["finish"] == "running"
        since = (r["finish_started"] if finish else r["started"]) or r["started"]
        out["runs"][str(r["task"])] = {"agent": r["backend"], "model": r["model"], "minutes": _minutes(since),
                                       "finish": finish}
    for r in runs.pending_finishes():
        if ids is None or r["task"] in ids:
            out["pending_finishes"][str(r["task"])] = ""
    if not out["alive"]:
        return out
    for tid, (event, data) in runs.latest_events(ids, row["events"]).items():
        if event != "waiting":
            continue
        try:
            details = json.loads(data)
            why = details.get("why")
        except (TypeError, ValueError, AttributeError):
            continue  # one bad event: skipped, the others still read
        if not isinstance(why, str) or not why.strip():
            continue
        why = why.strip().splitlines()[0]
        if details.get("free_at") and str(tid) not in out["limits"]:
            continue
        out["waiting"][str(tid)] = why
        if str(tid) in out["pending_finishes"]:
            out["pending_finishes"][str(tid)] = why
    return out


def snapshot(api, payload) -> dict:
    """tasks:live: {ids} -> the runner's live picture."""
    with Store(api, readonly=True, scoped=False) as store:
        if not store.exists:
            return {"alive": False, "runs": {}, "waiting": {}, "limits": {}, "pending_finishes": {}}
        return read(Runs(store), payload["ids"])


def slot_note(api, payload) -> str | None:
    """slots:note: a slot whose task is in a suspended chain lives there until the chain resumes."""
    m = TASK_ID.match(payload["task"])
    if not m:
        return None
    with Store(api, readonly=True, scoped=False) as store:
        if not store.exists:
            return None
        roots = sorted(root for root, held in store.suspended().items() if int(m.group(1)) in held)
    return "held by suspended chain " + " ".join(f"#{r}" for r in roots) if roots else None
