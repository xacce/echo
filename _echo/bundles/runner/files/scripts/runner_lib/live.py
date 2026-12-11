"""What the runner is doing, read only, for other software: the runs in flight and the reason a task waits.

The tasks bundle's `echo:status` reporter asks this module (bundle runner, when it is installed) for what a chain's
card says: the task that runs, its agent and model, for how many minutes; why a task the runner does not start waits.
The state is the one the runner already keeps in the tasks database (`runs`, `runner`, `runner_events`, `limits`):
nothing is created or written, a database the runner never touched answers "nothing runs". A database that does not
answer as expected (an old table, a busy or unreadable file) is the same "nothing runs", never a crash of the block.
"""
import json
import sqlite3
from datetime import datetime, timezone

DEAD_AFTER = 60  # seconds without a heartbeat: the runner is gone (`RunnerDB.DEAD_AFTER` in db.py)


def _empty() -> dict:
    """Nothing runs: a database the runner never wrote, or one without its tables."""
    return {"alive": False, "runs": {}, "waiting": {}, "limits": {}}


def _ago(iso) -> float | None:
    """Seconds since an ISO timestamp; None when it cannot be read (an old or broken value)."""
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds()
    except (TypeError, ValueError):
        return None


def _minutes(since) -> int:
    age = _ago(since)
    return int(max(0.0, age) // 60) if age is not None else 0


def snapshot(db) -> dict:
    """{"alive", "runs", "waiting", "limits"} from the tasks database `db` (a connection), read only.

    runs: task -> {agent, model, minutes, finish}, every session and every `finish` in flight (minutes since it
    started; of two runs of one task, the newest); a session that ended and whose `finish` runs is reported once, as
    the finish.
    waiting: task -> why, the reason the runner last gave for not starting it (its latest event is `waiting`), only
    while the runner is alive: a stopped runner leaves no reason that reads as current.
    limits: backend -> until, the backends out of their usage limit.
    """
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"runner", "runs"} <= tables:
            return _empty()
        row = db.execute("SELECT pid, heartbeat FROM runner WHERE id=1").fetchone()
        age = _ago(row[1]) if row else None
        alive = bool(row and row[0] is not None and age is not None and age < DEAD_AFTER)
        out = {"alive": alive, "runs": {}, "waiting": {}, "limits": {}}
        for r in db.execute("SELECT task, backend, model, started, finish_started, finish FROM runs "
                            "WHERE ended IS NULL OR finish='running' ORDER BY id"):
            finish = r[5] == "running"
            since = (r[4] if finish else r[3]) or r[3]
            out["runs"][r[0]] = {"agent": r[1], "model": r[2], "minutes": _minutes(since), "finish": finish}
        if "limits" in tables:
            out["limits"] = {r[0]: r[1] for r in db.execute("SELECT backend, until FROM limits")}
        if alive and "runner_events" in tables:
            last = db.execute("SELECT task, event, data FROM runner_events WHERE id IN "
                              "(SELECT MAX(id) FROM runner_events WHERE task IS NOT NULL GROUP BY task)").fetchall()
            for r in last:
                if r[1] != "waiting":
                    continue
                try:
                    why = json.loads(r[2]).get("why")
                except (TypeError, ValueError):
                    continue
                if isinstance(why, str) and why.strip():
                    out["waiting"][r[0]] = why.strip().splitlines()[0]
        return out
    except sqlite3.Error:
        return _empty()
