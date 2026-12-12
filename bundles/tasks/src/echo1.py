"""core:import of tasks: echo 1's task database (`tasks/tasks.db`: tasks, chains, runs, the runner's events) into the
clone's store, ids kept, and the model tiers and type agents of config.json. echo 1's runner must be stopped and no
run unfinished: a live one would go on writing the old database. The runner's row is not carried (echo 2's runner
takes its place anew); a chain started under echo 1 has no build (it runs on the project's pin)."""
import sqlite3
from pathlib import Path

from .runs import DEAD_AFTER, ago
from .store import GONE, Store

UNUSED = ("segments", "segment_tasks")  # echo 1 tables no code read


def take(api, payload: dict) -> dict:
    v1 = Path(payload["v1"])
    cfg = api.echo1_config(v1)
    configure = {k: cfg[k] for k in ("tiers", "type_agents") if k in cfg}
    src = v1 / "tasks" / "tasks.db"
    if src.is_file():
        _quiet(api, src)
    with Store(api, scoped=False) as store:
        counts = api.echo1_tables(src, store.db, drop=UNUSED)
        with store.db:
            store.db.execute("DELETE FROM runner")
        wf = store.workflow
        notes = [", ".join(f"{t} {n}" for t, n in counts.items() if n and not t.startswith("-"))] if any(
            n for t, n in counts.items() if not t.startswith("-")) else []
        notes += [f"{n} rows of echo 1's unused table {t[1:]} not carried" for t, n in counts.items() if t.startswith("-")]
        if counts.get("tasks"):
            by = store.db.execute("SELECT status, COUNT(*) FROM tasks GROUP BY status ORDER BY status").fetchall()
            notes.append("tasks by status: " + ", ".join(f"{s} {n}" for s, n in by))
            odd = [s for s, _ in by if s not in wf.statuses]
            if odd:
                notes.append(f"statuses no unit gives here: {', '.join(odd)}")
            for t, n, live in store.db.execute(
                    f"SELECT type, COUNT(*), SUM(status NOT IN ({','.join('?' * len(GONE))})) FROM tasks "
                    "GROUP BY type ORDER BY type", GONE):
                if t not in wf.known:
                    notes.append(f"type {t}: {n} tasks ({live} not finished), no unit gives it here")
    return {"configure": {"tasks": configure} if configure else {},
            "took": ["tasks/tasks.db", "tasks/.gitignore", "tasks/tasks.db-wal", "tasks/tasks.db-shm", "config.json:tiers",
                     "config.json:type_agents"], "notes": notes}


def _quiet(api, src: Path) -> None:
    """echo 1's runner stopped and every run of it ended: else it goes on writing the old database."""
    c = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True)
    try:
        r = c.execute("SELECT pid, host, heartbeat FROM runner").fetchone()
        open_runs = c.execute("SELECT COUNT(*) FROM runs WHERE ended IS NULL").fetchone()[0]
    except sqlite3.Error as e:
        raise api.EchoError(f"{src}: {e}")
    finally:
        c.close()
    if r is not None and r[0] is not None and ago(r[2]) < DEAD_AFTER:
        raise api.EchoError(f"echo 1's runner is running (pid {r[0]} on {r[1]}): stop it, then import")
    if open_runs:
        raise api.EchoError(f"echo 1 has {open_runs} unfinished runs: let them end, then import")
