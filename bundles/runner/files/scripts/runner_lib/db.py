"""The runner's tables, in the tasks database: the runner itself (one row), its runs, its event log."""
import json
import os
import socket
from datetime import datetime, timedelta, timezone

from tasks_lib.store import Store, now

SCHEMA = """
CREATE TABLE IF NOT EXISTS runner (id INTEGER PRIMARY KEY CHECK (id = 1), pid INTEGER, host TEXT, started TEXT,
    heartbeat TEXT, threads INTEGER, stop INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, task INTEGER NOT NULL, backend TEXT, model TEXT,
    session TEXT, chat TEXT, log TEXT, cwd TEXT, pid INTEGER, started TEXT NOT NULL, ended TEXT, code INTEGER,
    state TEXT NOT NULL, note TEXT);
CREATE TABLE IF NOT EXISTS runner_events (id INTEGER PRIMARY KEY, time TEXT NOT NULL, task INTEGER, run INTEGER,
    event TEXT NOT NULL, data TEXT NOT NULL);
"""
DEAD_AFTER = 60  # seconds without a heartbeat: the runner is gone


def ago(iso: str | None) -> float:
    if not iso:
        return float("inf")
    return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds()


class RunnerDB:
    def __init__(self, store: Store):
        self.store = store
        self.db = store.db
        self.db.executescript(SCHEMA)

    def event(self, event: str, task: int | None = None, run: int | None = None, **data) -> None:
        with self.db:
            self.db.execute("INSERT INTO runner_events (time, task, run, event, data) VALUES (?,?,?,?,?)",
                            (now(), task, run, event, json.dumps(data, ensure_ascii=False)))

    def events(self, task: int | None = None, tail: int = 50) -> list[dict]:
        q, args = "SELECT * FROM runner_events", ()
        if task is not None:
            q, args = q + " WHERE task=?", (task,)
        rows = self.db.execute(q + " ORDER BY id DESC LIMIT ?", (*args, tail)).fetchall()
        return [{"time": r["time"], "task": r["task"], "run": r["run"], "event": r["event"], **json.loads(r["data"])}
                for r in reversed(rows)]

    # --- the one runner ---

    def row(self):
        return self.db.execute("SELECT * FROM runner WHERE id=1").fetchone()

    def alive(self) -> bool:
        r = self.row()
        return r is not None and r["pid"] is not None and ago(r["heartbeat"]) < DEAD_AFTER

    def acquire(self, threads: int) -> str | None:
        """Takes the runner's place; returns why not when another runner holds it."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            r = self.row()
            if r is not None and r["pid"] is not None and ago(r["heartbeat"]) < DEAD_AFTER:
                return f"a runner is already running: pid {r['pid']} on {r['host']}, since {r['started']}"
            t = now()
            self.db.execute("INSERT OR REPLACE INTO runner (id, pid, host, started, heartbeat, threads, stop) "
                            "VALUES (1,?,?,?,?,?,0)", (os.getpid(), socket.gethostname(), t, t, threads))
        return None

    def beat(self) -> bool:
        """Heartbeat; False when a stop was asked."""
        with self.db:
            self.db.execute("UPDATE runner SET heartbeat=? WHERE id=1", (now(),))
        r = self.row()
        return not r["stop"]

    def release(self) -> None:
        with self.db:
            self.db.execute("UPDATE runner SET pid=NULL, heartbeat=NULL WHERE id=1")

    def ask_stop(self) -> bool:
        with self.db:
            return bool(self.db.execute("UPDATE runner SET stop=1 WHERE id=1 AND pid IS NOT NULL").rowcount)

    # --- runs ---

    def add_run(self, task: int, **cols) -> int:
        with self.db:
            return self.db.execute(
                "INSERT INTO runs (task, backend, model, session, chat, log, cwd, pid, started, state) "
                "VALUES (?,?,?,?,?,?,?,?,?, 'running')",
                (task, cols.get("backend"), cols.get("model"), cols.get("session"), cols.get("chat"),
                 cols.get("log"), cols.get("cwd"), cols.get("pid"), now())).lastrowid

    def update_run(self, rid: int, **cols) -> None:
        with self.db:
            for k, v in cols.items():
                self.db.execute(f"UPDATE runs SET {k}=? WHERE id=?", (v, rid))

    def end_run(self, rid: int, state: str, code: int | None = None, note: str = "") -> None:
        self.update_run(rid, ended=now(), state=state, code=code, note=note)

    def run(self, rid: int) -> dict:
        return dict(self.db.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone())

    def open_runs(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM runs WHERE ended IS NULL ORDER BY id")]

    def last_run(self, task: int) -> dict | None:
        r = self.db.execute("SELECT * FROM runs WHERE task=? ORDER BY id DESC LIMIT 1", (task,)).fetchone()
        return dict(r) if r else None

    def recent(self, task: int, n: int) -> list[str]:
        """States of the task's last n ended runs, newest first."""
        return [r[0] for r in self.db.execute(
            "SELECT state FROM runs WHERE task=? AND ended IS NOT NULL ORDER BY id DESC LIMIT ?", (task, n))]

    def count(self, task: int, state: str) -> int:
        return self.db.execute("SELECT COUNT(*) FROM runs WHERE task=? AND state=?", (task, state)).fetchone()[0]

    def prune(self, days: float) -> list[str]:
        """Deletes events and ended runs older than `days`; returns the log files of the deleted runs."""
        cut = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        with self.db:
            self.db.execute("DELETE FROM runner_events WHERE time < ?", (cut,))
            logs = [r[0] for r in self.db.execute("SELECT log FROM runs WHERE ended IS NOT NULL AND ended < ?", (cut,))
                    if r[0]]
            self.db.execute("DELETE FROM runs WHERE ended IS NOT NULL AND ended < ?", (cut,))
        return logs
