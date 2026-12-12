"""What the runner is doing, read only, for other software: the runs in flight and the reason a task waits.

The tasks bundle's `echo:status` reporter asks this module (bundle runner, when it is installed) for what a chain's
card says: the task that runs, its agent and model, for how many minutes; why a task the runner does not start waits.
The state is the one the runner already keeps in the tasks database (`runs`, `runner`, `runner_events`, `limits`):
nothing is created or written, a database the runner never touched answers "nothing runs". A database that does not
answer as expected (an old table, a busy or unreadable file) keeps what is known (a fresh heartbeat still says the
runner is alive) and reports the rest as unavailable, never as a crash of the block.

Only current facts are returned: a `waiting` event from before this runner started (a restart revives nothing), or
one about a usage limit that has reset since, is not a reason now. A task whose id is not among the ones asked for is
not looked at: the reporter filters the history in SQL.
"""
import json
import re
import sqlite3
from datetime import datetime, timezone

try:  # one threshold for the runner and every reader of its heartbeat
    from .db import DEAD_AFTER
except ImportError:  # a bundle without db.py beside it: the value the runner has always used
    DEAD_AFTER = 60
LIMIT = re.compile(r"usage limit until (\S+)")


def _empty() -> dict:
    """Nothing runs: a database the runner never wrote, or one without its tables."""
    return {"alive": False, "runs": {}, "waiting": {}, "limits": {}, "runs_unavailable": False}


def _ago(iso) -> float | None:
    """Seconds since an ISO timestamp; None when it cannot be read (an old or broken value)."""
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds()
    except (TypeError, ValueError):
        return None


def _minutes(since) -> int:
    age = _ago(since)
    return int(max(0.0, age) // 60) if age is not None else 0


def _future(until) -> bool:
    """An ISO timestamp still ahead of now; a value that cannot be read is not one."""
    age = _ago(until)
    return age is not None and age < 0


def _markers(values) -> str:
    return ",".join("?" * len(values))


def snapshot(db, tasks: set[int] | None = None) -> dict:
    """{"alive", "runs", "waiting", "limits", "runs_unavailable"} from the tasks database `db` (a connection),
    read only. `tasks`: the ids to look at (the units in work); None: all.

    runs: task -> {agent, model, minutes, finish}, every session and every `finish` in flight (minutes since it
    started; of two runs of one task, the newest); a session that ended and whose `finish` runs is reported once, as
    the finish.
    waiting: task -> why, the reason the runner last gave for not starting it (its latest event is `waiting`), only
    while the runner is alive, from this runner's start on, and not past a usage limit it named: a stopped runner or
    an old generation leaves no reason that reads as current.
    limits: backend -> until, the backends out of their usage limit (past ones are not here).
    runs_unavailable: the runner is known but its runs could not be read (an old table): the cards say what runs is
    unknown, not that the runner stopped.
    """
    out = _empty()
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "runner" not in tables:
            return out
        row = db.execute("SELECT pid, heartbeat, started FROM runner WHERE id=1").fetchone()
        age = _ago(row[1]) if row else None
        started = row[2] if row else None
        out["alive"] = bool(row and row[0] is not None and age is not None and age < DEAD_AFTER)
    except sqlite3.Error:
        return out
    if "limits" in tables:
        try:
            out["limits"] = {r[0]: r[1] for r in db.execute("SELECT backend, until FROM limits")
                             if _future(r[1])}
        except sqlite3.Error:
            pass
    if "runs" not in tables:
        out["runs_unavailable"] = True
    else:
        q = ("SELECT task, backend, model, started, finish_started, finish FROM runs "
             "WHERE (ended IS NULL OR finish='running')")
        args: tuple = ()
        if tasks is not None:
            if not tasks:
                return out
            q += f" AND task IN ({_markers(tasks)})"
            args = tuple(tasks)
        try:
            for r in db.execute(q + " ORDER BY id", args):
                finish = r[5] == "running"
                since = (r[4] if finish else r[3]) or r[3]
                out["runs"][r[0]] = {"agent": r[1], "model": r[2], "minutes": _minutes(since), "finish": finish}
        except sqlite3.Error:  # an old `runs` table (no finish columns), or an unreadable one
            out["runs"], out["runs_unavailable"] = {}, True
    if out["alive"] and "runner_events" in tables:
        q = ("SELECT task, event, data FROM runner_events WHERE id IN "
             "(SELECT MAX(id) FROM runner_events WHERE task IS NOT NULL")
        args = []
        if tasks is not None:
            q += f" AND task IN ({_markers(tasks)})"
            args += list(tasks)
        if started:
            q += " AND time >= ?"  # this runner's generation: an old restart's waits are not current
            args.append(started)
        q += " GROUP BY task)"
        try:
            for r in db.execute(q, args):
                if r[1] != "waiting":
                    continue
                try:
                    data = json.loads(r[2])
                except (TypeError, ValueError):
                    continue  # one bad event: skipped, the others still read
                why = data.get("why") if isinstance(data, dict) else None
                if not isinstance(why, str) or not why.strip():
                    continue
                why = why.strip().splitlines()[0]
                m = LIMIT.search(why)
                if m and m.group(1) not in out["limits"].values():
                    continue  # the limit it names has reset: the wait is over
                out["waiting"][r[0]] = why
        except sqlite3.Error:
            pass
    return out
