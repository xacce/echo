"""Archive pre-client task selectors and make room for a recoverable client request."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone


def archive(db):
    """Keep the original values in the task log, regardless of task status."""
    rows = db.execute("SELECT task, key, value FROM fields WHERE key IN "
                      "('tier', 'agent', 'model', 'fallback', 'effort') ORDER BY task, key").fetchall()
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    db.executemany("INSERT INTO log(task, time, event, data) VALUES (?, ?, 'field_removed', ?)",
                   ((tid, stamp, json.dumps({"key": key, "value": json.loads(value)})) for tid, key, value in rows))
    db.executemany("DELETE FROM fields WHERE task=? AND key=?", ((tid, key) for tid, key, _ in rows))


def up(store):
    path = store / "tasks.db"
    if not path.exists():
        return
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        archive(db)
        db.execute("ALTER TABLE runs ADD COLUMN request TEXT")
