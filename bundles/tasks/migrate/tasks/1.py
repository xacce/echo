"""Archive pre-client task selectors and make room for a recoverable client request."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone


def archive(db):
    """Keep the original values in the task log, regardless of task status."""
    rows = db.execute("SELECT f.task, f.key, f.value, t.status FROM fields f JOIN tasks t ON t.id=f.task "
                      "WHERE f.key IN ('tier', 'agent', 'model', 'fallback', 'effort') OR "
                      "(f.key='work_tier' AND t.type='tests-repair') ORDER BY f.task, f.key").fetchall()
    notes = [f"tests-repair #{tid} had work_tier={value}. Set work_model_tag and any "
             "work_agent_tags for the work it creates before restarting the runner."
             for tid, key, value, status in rows
             if key == "work_tier" and status not in ("done", "closed", "dropped")]
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    db.executemany("INSERT INTO log(task, time, event, data) VALUES (?, ?, 'field_removed', ?)",
                   ((tid, stamp, json.dumps({"key": key, "value": json.loads(value)})) for tid, key, value, _ in rows))
    db.executemany("DELETE FROM fields WHERE task=? AND key=?", ((tid, key) for tid, key, _, _ in rows))
    return notes


def up(store):
    path = store / "tasks.db"
    if not path.exists():
        return
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        notes = archive(db)
        db.execute("ALTER TABLE runs ADD COLUMN request TEXT")
    for note in notes:
        print(note)
