"""The runner's tables, in the tasks database: the runner itself (one row), its runs, its event log."""
import json
import os
import socket
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import agents
from tasks_lib.store import Store, now

SCHEMA = """
CREATE TABLE IF NOT EXISTS runner (id INTEGER PRIMARY KEY CHECK (id = 1), pid INTEGER, host TEXT, started TEXT,
    heartbeat TEXT, threads INTEGER, stop INTEGER NOT NULL DEFAULT 0, events INTEGER);
CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, task INTEGER NOT NULL, backend TEXT, model TEXT,
    session TEXT, chat TEXT, log TEXT, cwd TEXT, pid INTEGER, started TEXT NOT NULL, ended TEXT, code INTEGER,
    state TEXT NOT NULL, note TEXT, finish TEXT, finish_started TEXT, spend TEXT);
CREATE TABLE IF NOT EXISTS runner_events (id INTEGER PRIMARY KEY, time TEXT NOT NULL, task INTEGER, run INTEGER,
    event TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS limits (backend TEXT PRIMARY KEY, until TEXT NOT NULL, note TEXT);
"""
DEAD_AFTER = 60  # seconds without a heartbeat: the runner is gone
BEAT_SECONDS = 5


def ago(iso: str | None) -> float:
    if not iso:
        return float("inf")
    return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds()


class RunnerDB:
    def __init__(self, store: Store):
        self.store = store
        self.db = store.db
        self.db.executescript(SCHEMA)
        have = {r["name"] for r in self.db.execute("PRAGMA table_info(runs)")}
        with self.db:
            for col in ("finish", "finish_started", "spend"):
                if col not in have:  # a database made before finish ran in the background, or before spend
                    self.db.execute(f"ALTER TABLE runs ADD COLUMN {col} TEXT")
        if "events" not in {r["name"] for r in self.db.execute("PRAGMA table_info(runner)")}:
            with self.db:  # a database made before a restart was told from the previous runner's events
                self.db.execute("ALTER TABLE runner ADD COLUMN events INTEGER")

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
            # The event id at this start: a restart in the same second must not read the previous runner's waits as
            # its own (the time has seconds, the id does not).
            start_event = self.db.execute("SELECT COALESCE(MAX(id), 0) FROM runner_events").fetchone()[0]
            self.db.execute("INSERT OR REPLACE INTO runner (id, pid, host, started, heartbeat, threads, stop, events) "
                            "VALUES (1,?,?,?,?,?,0,?)",
                            (os.getpid(), socket.gethostname(), t, t, threads, start_event))
        return None

    def beat(self) -> bool:
        """Heartbeat; False when a stop was asked."""
        with self.db:
            self.db.execute("UPDATE runner SET heartbeat=? WHERE id=1", (now(),))
        return not self.stop_asked()

    def stop_asked(self) -> bool:
        r = self.row()
        return r is None or bool(r["stop"])

    def pulse(self) -> "Pulse":
        return Pulse(self.db.execute("PRAGMA database_list").fetchone()["file"])

    def release(self) -> None:
        with self.db:
            self.db.execute("UPDATE runner SET pid=NULL, heartbeat=NULL WHERE id=1")

    def ask_stop(self) -> bool:
        with self.db:
            return bool(self.db.execute("UPDATE runner SET stop=1 WHERE id=1 AND pid IS NOT NULL").rowcount)

    # --- agents' usage limits ---

    def set_limit(self, backend: str, until: str, note: str = "") -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO limits (backend, until, note) VALUES (?,?,?)", (backend, until, note))

    def limits(self) -> dict[str, str]:
        """Backends out of their usage limit: backend -> when it resets (ISO, UTC); past ones are dropped."""
        with self.db:
            self.db.execute("DELETE FROM limits WHERE until <= ?", (now(),))
        return {r["backend"]: r["until"] for r in self.db.execute("SELECT * FROM limits ORDER BY backend")}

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
        self.record_spend(rid)

    def record_spend(self, rid: int) -> None:
        """What the run's agent spent (agents.spend: tokens, cost) into the run's column `spend`, as JSON; nothing
        when the backend tells nothing. Never fails the run: a source that cannot be read leaves its error."""
        r = self.run(rid)
        try:
            spent = agents.spend(r["backend"] or "", r["session"], r["chat"], r["started"])
        except Exception as e:  # a transcript or a database of another version: the run stands
            spent = {"error": f"{type(e).__name__}: {e}"[:300]}
        if spent is not None:
            self.update_run(rid, spend=json.dumps(spent))

    def spends(self, tasks: set[int] | None = None) -> list[dict]:
        """The runs that recorded a spend (of `tasks`, all when None), oldest first: run, task, backend, model,
        started, state, spend."""
        rows = self.db.execute("SELECT id, task, backend, model, started, state, spend FROM runs "
                               "WHERE spend IS NOT NULL ORDER BY id").fetchall()
        return [{**dict(r), "run": r["id"], "spend": json.loads(r["spend"])} for r in rows
                if tasks is None or r["task"] in tasks]

    def run(self, rid: int) -> dict:
        return dict(self.db.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone())

    def has_run(self, rid: int) -> bool:
        return self.db.execute("SELECT 1 FROM runs WHERE id=?", (rid,)).fetchone() is not None

    def open_runs(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM runs WHERE ended IS NULL ORDER BY id")]

    def finishing(self) -> list[dict]:
        """Runs whose session ended and whose type's `finish` has not."""
        return [dict(r) for r in self.db.execute("SELECT * FROM runs WHERE finish='running' ORDER BY id")]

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


class Pulse:
    """The heartbeat in a thread of its own, on a connection of its own: the loop may wait on a `prepare`, and the
    runner must not look gone meanwhile (a second runner would take its place)."""

    def __init__(self, path: str, every: float = BEAT_SECONDS):
        self.path, self.every = path, every
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)

    def start(self) -> "Pulse":
        self.thread.start()
        return self

    def loop(self) -> None:
        db = sqlite3.connect(self.path, timeout=30)
        try:
            while True:
                try:
                    with db:
                        db.execute("UPDATE runner SET heartbeat=? WHERE id=1 AND pid=?", (now(), os.getpid()))
                except sqlite3.Error:
                    pass  # a busy database: the next beat
                if self.stopping.wait(self.every):
                    return
        finally:
            db.close()

    def stop(self) -> None:
        self.stopping.set()
        self.thread.join()
