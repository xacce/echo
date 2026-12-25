"""Runs (exported): the runner's ledger in the tasks database (tables in store.SCHEMA): the one runner of the clone
(its row: pid, heartbeat, a stop asked), its runs (a session of an agent on a task, then the task type's finish), its
events. Tasks owns the tables, so the hand-in, the guard against an ended run and the
exclusion read them as its own; the runner writes them through `Runs`, any reader reads them through it too (a
read-only store reads, never writes).

A run: task, backend (the instance name), model (the registry key), session (the echo ID), chat, log, cwd, pid, build (the set it ran on), started, ended, code, state
(running, ended, failed, stuck, limited_wait, no_candidate, interrupted, cancelled, unfinished), note, finish (pending, running, ok, failed, cancelled),
finish_started, spend (JSON, what its agent spent), request (JSON, client filters and retry data)."""
import json
import os
import socket
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from .store import Store, now

CLIENT_WAITS = ("no_candidate", "limited_wait")
WAIT_PARAMS = ",".join("?" for _ in CLIENT_WAITS)
DEAD_AFTER = 60  # seconds without a heartbeat: the runner is gone
BEAT_SECONDS = 5
DEFAULT_SLICE = 900  # ids per `IN (...)` when the connection does not say its variable limit


def ago(iso: str | None) -> float:
    """Seconds since an ISO time; infinite for none or one that cannot be read."""
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds()
    except (TypeError, ValueError):
        return float("inf")


class ClientWait(NamedTuple):
    free_at: str | None
    message: str


class Runs:
    def __init__(self, store: Store):
        self.store, self.db = store, store.db

    # --- events ---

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

    def latest_events(self, tasks: list[int] | None, after: int | None) -> dict[int, tuple[str, str]]:
        """Each task's latest event with an id over `after` (a runner's generation): task -> (event, data JSON)."""
        out = {}
        for part in self._slices(tasks):
            q, args = "SELECT MAX(id) FROM runner_events WHERE task IS NOT NULL", []
            if part is not None:
                q += f" AND task IN ({','.join('?' * len(part))})"
                args += part
            if after is not None:
                q += " AND id > ?"
                args.append(after)
            for r in self.db.execute(f"SELECT task, event, data FROM runner_events WHERE id IN ({q} GROUP BY task)",
                                     args):
                out[r["task"]] = (r["event"], r["data"])
        return out

    # --- the one runner ---

    def row(self) -> sqlite3.Row | None:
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

    def stop_asked(self) -> bool:
        r = self.row()
        return r is None or bool(r["stop"])

    def pulse(self) -> "Pulse":
        return Pulse(str(self.store.path))

    def release(self) -> None:
        with self.db:
            self.db.execute("UPDATE runner SET pid=NULL, heartbeat=NULL WHERE id=1")

    def ask_stop(self) -> bool:
        with self.db:
            return bool(self.db.execute("UPDATE runner SET stop=1 WHERE id=1 AND pid IS NOT NULL").rowcount)

    @staticmethod
    def request(run: dict | None) -> dict:
        """Legacy runs and tasks with no previous run have no client request."""
        return json.loads(run["request"]) if run and run.get("request") else {}

    def end_wait(self, rid: int, state: str, code: int, free_at: str | None, message: str, **cols) -> None:
        """Commit the client session, refusal and retry data together."""
        if state not in CLIENT_WAITS:
            raise ValueError(f"not a client wait: {state}")
        self.end_run(rid, state, code, json.dumps(ClientWait(free_at, message)._asdict()), **cols)

    @staticmethod
    def wait_info(run) -> ClientWait:
        note = json.loads(run["note"])
        return ClientWait(note["free_at"], note.get("message", ""))

    def waits(self) -> dict[str, str]:
        """Known future deadlines of tasks still waiting for a client retry."""
        rows = self.db.execute(
            "SELECT task, note FROM runs r JOIN tasks t ON t.id=r.task WHERE t.status='work' "
            f"AND r.state IN ({WAIT_PARAMS}) "
            "AND r.id=(SELECT MAX(id) FROM runs WHERE task=r.task)", CLIENT_WAITS)
        return {str(row["task"]): until for row in rows if (until := self.wait_info(row).free_at) and ago(until) < 0}

    # --- runs ---

    def add_run(self, task: int, **cols) -> int:
        with self.db:
            return self.db.execute(
                "INSERT INTO runs (task, backend, model, session, chat, log, cwd, pid, build, started, request, state) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?, 'running')",
                (task, cols.get("backend"), cols.get("model"), cols.get("session"), cols.get("chat"),
                 cols.get("log"), cols.get("cwd"), cols.get("pid"), cols.get("build"), now(), cols.get("request"))).lastrowid

    def update_run(self, rid: int, **cols) -> None:
        with self.db:
            for k, v in cols.items():
                self.db.execute(f"UPDATE runs SET {k}=? WHERE id=?", (v, rid))

    def end_run(self, rid: int, state: str, code: int | None = None, note: str = "", **cols) -> None:
        self.update_run(rid, ended=now(), state=state, code=code, note=note, **cols)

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
        """Runs whose finish process is going."""
        return [dict(r) for r in self.db.execute("SELECT * FROM runs WHERE finish='running' ORDER BY id")]

    def pending_finishes(self) -> list[dict]:
        """Runs whose finish waits to start (the chain's set is behind its branch, it is suspended, or no place is
        free): not an active process, but its task's finish is not concluded."""
        return [dict(r) for r in self.db.execute("SELECT * FROM runs WHERE finish='pending' ORDER BY id")]

    def in_flight(self, tasks: list[int] | None = None) -> list[dict]:
        """Every session and every running `finish` (of `tasks`, all when None), oldest first. A pending finish has no
        process: it is not here."""
        out = []
        for part in self._slices(tasks):
            q, args = "SELECT * FROM runs WHERE (ended IS NULL OR finish='running')", ()
            if part is not None:
                q, args = q + f" AND task IN ({','.join('?' * len(part))})", tuple(part)
            out += [dict(r) for r in self.db.execute(q + " ORDER BY id", args)]
        return sorted(out, key=lambda r: r["id"])

    def last_run(self, task: int) -> dict | None:
        r = self.db.execute("SELECT * FROM runs WHERE task=? ORDER BY id DESC LIMIT 1", (task,)).fetchone()
        return dict(r) if r else None

    def recent(self, task: int, n: int) -> list[str]:
        """States of the task's last n ended runs, newest first."""
        return [r[0] for r in self.db.execute(
            "SELECT state FROM runs WHERE task=? AND ended IS NOT NULL "
            f"AND state NOT IN ({WAIT_PARAMS}) ORDER BY id DESC LIMIT ?", (task, *CLIENT_WAITS, n))]

    def count(self, task: int, state: str) -> int:
        return self.db.execute("SELECT COUNT(*) FROM runs WHERE task=? AND state=?", (task, state)).fetchone()[0]

    def prune(self, days: float) -> list[str]:
        """Deletes events, ended runs older than `days` and their client results; returns the log files of the
        deleted runs. A pending or running finish stays (its current waiting event too), as does the current waiting
        event of an active task, until it settles or is cancelled."""
        cut = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        with self.db:
            self.db.execute(
                "DELETE FROM runner_events WHERE time < ? AND id NOT IN ("
                "SELECT MAX(e.id) FROM runner_events e JOIN tasks t ON t.id=e.task "
                "WHERE e.event='waiting' "
                "AND e.id=(SELECT MAX(x.id) FROM runner_events x WHERE x.task=e.task) "
                "AND (t.status IN ('open','repeat','work') "
                "OR EXISTS (SELECT 1 FROM runs r WHERE r.task=e.task AND r.finish='pending')) "
                "GROUP BY e.task)", (cut,))
            old = ("ended IS NOT NULL AND ended < ? "
                   "AND (finish IS NULL OR finish NOT IN ('pending','running')) "
                   "AND id NOT IN (SELECT MAX(r.id) FROM runs r JOIN tasks t ON t.id=r.task "
                   "WHERE t.status='work' GROUP BY r.task)")
            logs = [r[0] for r in self.db.execute(f"SELECT log FROM runs WHERE {old}", (cut,)) if r[0]]
            self.db.execute(f"DELETE FROM runs WHERE {old}", (cut,))
        return logs

    def _slices(self, tasks: list[int] | None) -> list[list[int] | None]:
        """`tasks` sliced to stay inside the connection's variable limit; [None] for all."""
        if tasks is None:
            return [None]
        try:
            size = max(1, self.db.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER) - 8)
        except (AttributeError, sqlite3.Error):
            size = DEFAULT_SLICE
        ids = sorted(tasks)
        return [ids[i:i + size] for i in range(0, len(ids), size)]


class Pulse:
    """The heartbeat in a thread of its own, on a connection of its own: the runner's loop may wait on a `prepare`,
    and it must not look gone meanwhile (a second runner would take its place)."""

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
