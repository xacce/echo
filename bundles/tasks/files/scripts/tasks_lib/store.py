"""The task store: one SQLite database per repo, `_echo/tasks/tasks.db` in the main checkout (never committed).

A task has an id, a type, a title, a status, labels, areas, fields (key -> JSON value), sections (name -> text,
optionally opening at a status), dependencies, findings and a log of every change. A released task is the root of a
chain: it and everything it depends on; a static chain takes no new tasks or links until its root is done. Statuses and the moves between
them come from `_echo/scripts/tasks.d/*.json` (one file per bundle or the project's own). A backlog item is a task
labelled `backlog`: it takes no dependencies, is never released, opened or taken by the runner, and is closed into
a chain (status `closed`, field `closed_by`) or dropped.
"""
import json
import os
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY, type TEXT NOT NULL, title TEXT NOT NULL,
    status TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL, origin INTEGER);
CREATE TABLE IF NOT EXISTS labels (task INTEGER NOT NULL, label TEXT NOT NULL, PRIMARY KEY (task, label));
CREATE TABLE IF NOT EXISTS areas (task INTEGER NOT NULL, area TEXT NOT NULL, PRIMARY KEY (task, area));
CREATE TABLE IF NOT EXISTS fields (task INTEGER NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY (task, key));
CREATE TABLE IF NOT EXISTS sections (task INTEGER NOT NULL, name TEXT NOT NULL, text TEXT NOT NULL,
    opens_at TEXT, pos INTEGER NOT NULL, PRIMARY KEY (task, name));
CREATE TABLE IF NOT EXISTS deps (task INTEGER NOT NULL, on_task INTEGER NOT NULL, PRIMARY KEY (task, on_task));
CREATE TABLE IF NOT EXISTS findings (id INTEGER PRIMARY KEY, task INTEGER NOT NULL, text TEXT NOT NULL,
    time TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, task INTEGER NOT NULL, time TEXT NOT NULL,
    event TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chains (root INTEGER PRIMARY KEY, mode TEXT NOT NULL, released TEXT NOT NULL);
"""
START = "draft"  # a new task; outside the runner's pool
POOL = "open"  # a task the runner may take once its dependencies are done
SCOPE_ENV = "ECHO_TASK_SCOPE"  # set by whoever runs an agent on one task: the agent then sees only that task
MODES = ("static", "dynamic")  # a chain's plan is fixed once released, or may grow
FINISHED = ("done", "dropped")  # a chain whose root is here holds nothing any more
BACKLOG = "backlog"  # the label of a backlog item: a draft with no chain, no dependencies; it lies there until sorted out
CLOSED = "closed"  # a backlog item that went into a chain: only `backlog close` moves a task here
CLOSED_BY = "closed_by"  # the field of a closed backlog item: the id of the chain it went into
GONE = (CLOSED, *FINISHED)  # a backlog item here is no longer lying there


class TaskError(Exception):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def main_checkout(cwd: Path) -> Path:
    r = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8")
    if r.returncode != 0:
        raise TaskError("not inside a git repository")
    return Path(r.stdout.splitlines()[0].split(" ", 1)[1])


class Workflow:
    """Statuses, allowed moves and task type scripts, merged from every `tasks.d/*.json`:
    {"statuses": [...], "moves": [[from, to]], "types": {"TYPE": "scripts/x.py"}, "own_model": ["TYPE"],
    "default_tier": {"TYPE": "TIER"}}; `*` as `from` means any status. A type in `own_model` brings its model itself (its
    `prepare` names the agent and model), so its tasks need no tier. A type in `default_tier` gets that tier when it is
    made with no model named."""

    def __init__(self, files: list[Path]):
        self.statuses: list[str] = []
        self.moves: set[tuple[str, str]] = set()
        self.types: dict[str, str] = {}
        self.own_model: set[str] = set()
        self.default_tier: dict[str, str] = {}
        for f in sorted(files):
            try:
                d = json.loads(f.read_text(encoding="utf-8-sig"))
                for s in d.get("statuses", []):
                    if s not in self.statuses:
                        self.statuses.append(s)
                self.moves |= {(a, b) for a, b in d.get("moves", [])}
                self.types.update(d.get("types", {}))
                self.own_model |= set(d.get("own_model", []))
                self.default_tier.update(d.get("default_tier", {}))
            except (ValueError, TypeError) as e:
                raise TaskError(f"{f}: {e}")
        if START not in self.statuses or POOL not in self.statuses:
            raise TaskError(f"no status {START!r} or {POOL!r}: is the tasks bundle installed "
                            "(_echo/scripts/tasks.d/tasks.json)?")

    def check(self, old: str, new: str) -> None:
        if new not in self.statuses:
            raise TaskError(f"unknown status {new!r}; statuses: {', '.join(self.statuses)}")
        if old == new:
            return
        if (old, new) not in self.moves and ("*", new) not in self.moves:
            allowed = sorted(b for a, b in self.moves if a in (old, "*") and b != old)
            raise TaskError(f"cannot move from {old!r} to {new!r}; from {old!r}: {', '.join(allowed) or 'nothing'}")


class Store:
    def __init__(self, main: Path):
        self.main = main
        self.echo = main / "_echo"
        d = self.echo / "tasks"
        d.mkdir(parents=True, exist_ok=True)
        ignore = d / ".gitignore"
        if not ignore.exists():
            ignore.write_text("*\n", encoding="utf-8")
        self.db = sqlite3.connect(d / "tasks.db", timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.workflow = Workflow(list((self.echo / "scripts" / "tasks.d").glob("*.json")))
        scope = os.environ.get(SCOPE_ENV)
        self.scope = int(scope) if scope else None

    # --- scope: an agent run on one task sees that task, the tasks it made and what they depend on;
    # it changes only that task and the tasks it made ---

    def own(self) -> set[int] | None:
        if self.scope is None:
            return None
        return {self.scope, *(r[0] for r in self.db.execute("SELECT id FROM tasks WHERE origin=?", (self.scope,)))}

    def visible(self) -> set[int] | None:
        own = self.own()
        if own is None:
            return None
        seen, todo = set(), list(own)
        while todo:
            t = todo.pop()
            if t not in seen:
                seen.add(t)
                todo += [r[0] for r in self.db.execute("SELECT on_task FROM deps WHERE task=?", (t,))]
        return seen

    def _get(self, tid: int) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        vis = self.visible()
        if row is None or vis is not None and tid not in vis:
            raise TaskError(f"no task {tid}")
        return row

    def _writable(self, tid: int) -> sqlite3.Row:
        row = self._get(tid)
        if self.scope is not None and tid not in self.own():
            raise TaskError(f"task {tid}: you work on task {self.scope}; only it and the tasks you made can be changed")
        return row

    # --- chains: a released task and everything it depends on ---

    def chain(self, root: int, mode: str | None = None) -> str:
        """The mode of the chain released with `root`; sets it when `mode` is given."""
        self._get(root)
        row = self.db.execute("SELECT mode FROM chains WHERE root=?", (root,)).fetchone()
        if row is None:
            raise TaskError(f"task {root} was not released, so it heads no chain")
        if mode is None or mode == row["mode"]:
            return row["mode"]
        if mode not in MODES:
            raise TaskError(f"unknown chain mode {mode!r}; modes: {', '.join(MODES)}")
        if self.scope is not None:
            raise TaskError(f"chain {root} is {row['mode']}; its mode is the user's call, not changed from a task run")
        with self.db:
            self.db.execute("UPDATE chains SET mode=? WHERE root=?", (mode, root))
            self._log(root, "chain_mode", mode=mode)
        return mode

    def released(self, root: int, mode: str) -> None:
        """`root` was released: it heads a chain from now on; a chain released before keeps its mode."""
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO chains VALUES (?,?,?)", (root, mode, now()))

    def joins(self, linked) -> int | None:
        """A new task or link touching `linked`: refused when one of them is in a static chain still going; else
        the root of a dynamic chain it joins, if any."""
        dynamic = None
        for root, mode in self.db.execute("SELECT c.root, c.mode FROM chains c JOIN tasks t ON t.id = c.root "
                                          f"WHERE t.status NOT IN ({','.join('?' * len(FINISHED))}) ORDER BY c.root",
                                          FINISHED).fetchall():
            held = {root} | self._ancestors(root)
            for tid in linked:
                if tid not in held:
                    continue
                if mode == "static":
                    raise TaskError(self._static(tid, root))
                dynamic = dynamic or root
        return dynamic

    def _static(self, tid: int, root: int) -> str:
        text = f"task {tid} is in chain {root}, released as static: its plan is fixed, it takes no new tasks or links."
        if self.scope is not None:
            return (text + f" Planning is not your job here. Finish task {self.scope}; work outside it goes to "
                    f"the backlog: `python _echo/echo.py run tasks backlog \"title\" --body \"...\"`.")
        return text + f" To change the plan anyway: `python _echo/echo.py run tasks chain {root} dynamic`."

    def _log(self, tid: int, event: str, **data) -> None:
        t = now()
        self.db.execute("INSERT INTO log (task, time, event, data) VALUES (?,?,?,?)",
                        (tid, t, event, json.dumps(data, ensure_ascii=False)))
        self.db.execute("UPDATE tasks SET updated=? WHERE id=?", (t, tid))

    # --- changes ---

    def add(self, title: str, type_: str = "task", labels=(), areas=(), deps=(), fields=None,
            backlog: bool = False) -> int:
        labels = list(labels)
        if backlog or BACKLOG in labels:  # a backlog item however it was asked for: no links, no chain is touched
            if deps:
                raise TaskError("a backlog item takes no dependencies: it is sorted into a chain later")
            labels += [BACKLOG] * (BACKLOG not in labels)
        else:
            for d in deps:
                self._get(d)
            self.joins({*deps, *([self.scope] if self.scope is not None else [])})
        t = now()
        with self.db:
            tid = self.db.execute("INSERT INTO tasks (type, title, status, created, updated, origin) "
                                  "VALUES (?,?,?,?,?,?)", (type_, title, START, t, t, self.scope)).lastrowid
            self.db.executemany("INSERT OR IGNORE INTO labels VALUES (?,?)", [(tid, x) for x in labels])
            self.db.executemany("INSERT OR IGNORE INTO areas VALUES (?,?)", [(tid, x) for x in areas])
            self.db.executemany("INSERT OR IGNORE INTO deps VALUES (?,?)", [(tid, d) for d in deps])
            self.db.executemany("INSERT OR REPLACE INTO fields VALUES (?,?,?)",
                                [(tid, k, json.dumps(v, ensure_ascii=False)) for k, v in (fields or {}).items()])
            self._log(tid, "created", type=type_, title=title, labels=list(labels), areas=list(areas),
                      deps=list(deps), fields=fields or {})
        return tid

    def edit(self, tid: int, title: str | None = None, type_: str | None = None) -> None:
        self._writable(tid)
        with self.db:
            if title is not None:
                self.db.execute("UPDATE tasks SET title=? WHERE id=?", (title, tid))
            if type_ is not None:
                self.db.execute("UPDATE tasks SET type=? WHERE id=?", (type_, tid))
            self._log(tid, "edited", title=title, type=type_)

    def is_backlog(self, tid: int) -> bool:
        return self.db.execute("SELECT 1 FROM labels WHERE task=? AND label=?", (tid, BACKLOG)).fetchone() is not None

    def check_move(self, tid: int, status: str) -> str:
        """The current status, after checking that moving to `status` is allowed."""
        old = self._writable(tid)["status"]
        if status == POOL and old != POOL and self.is_backlog(tid):
            raise TaskError(f"task {tid} is a backlog item: it is not runnable as it is. Plan it into a chain "
                            f"(plan-tasks), or take it out of the backlog: `label {tid} {BACKLOG} --remove`")
        if status == CLOSED and old != CLOSED:  # whoever asks: the same rule as `backlog close`
            by = self._closed_by(tid)
            if not self.is_backlog(tid) or by is None:
                raise TaskError(f"task {tid}: only a backlog item goes to {CLOSED!r}, with "
                                "`backlog close ID --by CHAIN`")
            self._check_chain(by)
        self.workflow.check(old, status)
        return old

    def _closed_by(self, tid: int) -> int | None:
        row = self.db.execute("SELECT value FROM fields WHERE task=? AND key=?", (tid, CLOSED_BY)).fetchone()
        return json.loads(row[0]) if row else None

    def move(self, tid: int, status: str, reason: str = "") -> str:
        old = self.check_move(tid, status)
        with self.db:
            self.db.execute("UPDATE tasks SET status=? WHERE id=?", (status, tid))
            if old == CLOSED and status != CLOSED:  # reopened: the link to the chain goes
                self.db.execute("DELETE FROM fields WHERE task=? AND key=?", (tid, CLOSED_BY))
            self._log(tid, "moved", old=old, new=status, reason=reason)
        return old

    def claim(self, tid: int) -> bool:
        """Moves an open task to work unless someone else did first; True when this caller got it."""
        with self.db:
            got = self.db.execute("UPDATE tasks SET status='work' WHERE id=? AND status=? AND NOT EXISTS "
                                  "(SELECT 1 FROM labels WHERE task=? AND label=?)", (tid, POOL, tid, BACKLOG)).rowcount
            if got:
                self._log(tid, "moved", old=POOL, new="work", reason="taken by the runner")
        return bool(got)

    def release_order(self, tid: int) -> list[int]:
        """The task and everything it depends on that is still a draft, dependencies first."""
        self._get(tid)
        order: list[int] = []

        def visit(t: int) -> None:
            if t in order:
                return
            for (d,) in self.db.execute("SELECT on_task FROM deps WHERE task=? ORDER BY on_task", (t,)):
                visit(d)
            order.append(t)

        visit(tid)
        for t in order:
            if self.is_backlog(t):
                raise TaskError(f"task {t} is a backlog item: it is not runnable as it is. Plan it into a chain "
                                "(plan-tasks), then release the chain")
        return [t for t in order if self._get(t)["status"] == START]

    def _set_member(self, table: str, col: str, event: str, tid: int, value, on: bool) -> None:
        self._writable(tid)
        with self.db:
            if on:
                self.db.execute(f"INSERT OR IGNORE INTO {table} (task, {col}) VALUES (?,?)", (tid, value))
            else:
                self.db.execute(f"DELETE FROM {table} WHERE task=? AND {col}=?", (tid, value))
            self._log(tid, f"{event}_{'added' if on else 'removed'}", value=value)

    def label(self, tid: int, label: str, on: bool) -> None:
        if on and label == BACKLOG and not self.is_backlog(tid):
            row = self._get(tid)
            if row["status"] != START or self.db.execute("SELECT 1 FROM deps WHERE task=? OR on_task=?",
                                                         (tid, tid)).fetchone():
                raise TaskError(f"task {tid} cannot go to the backlog: only a draft with no dependencies and "
                                "nothing depending on it can (a backlog item is not part of a chain)")
        if not on and label == BACKLOG and self._get(tid)["status"] == CLOSED:
            raise TaskError(f"task {tid} is a closed backlog item: `backlog reopen {tid}` first, then take the label off")
        self._set_member("labels", "label", "label", tid, label, on)

    def area(self, tid: int, area: str, on: bool) -> None:
        self._set_member("areas", "area", "area", tid, area, on)

    def dep(self, tid: int, on_task: int, on: bool) -> None:
        self._writable(tid)
        self._get(on_task)
        if on and (tid == on_task or tid in self._ancestors(on_task)):
            raise TaskError(f"task {tid} -> {on_task} makes a dependency cycle")
        if on:
            for t in (tid, on_task):
                if self.is_backlog(t):
                    raise TaskError(f"task {t} is a backlog item: it takes no dependencies")
            self.joins({tid, on_task})
        self._set_member("deps", "on_task", "dep", tid, on_task, on)

    def _ancestors(self, tid: int) -> set[int]:
        seen, todo = set(), [tid]
        while todo:
            for (d,) in self.db.execute("SELECT on_task FROM deps WHERE task=?", (todo.pop(),)):
                if d not in seen:
                    seen.add(d)
                    todo.append(d)
        return seen

    def field(self, tid: int, key: str, value=None, remove: bool = False) -> None:
        self._writable(tid)
        with self.db:
            if remove:
                self.db.execute("DELETE FROM fields WHERE task=? AND key=?", (tid, key))
            else:
                self.db.execute("INSERT OR REPLACE INTO fields VALUES (?,?,?)",
                                (tid, key, json.dumps(value, ensure_ascii=False)))
            self._log(tid, "field_removed" if remove else "field_set", key=key, value=None if remove else value)

    def section(self, tid: int, name: str, text: str | None, opens_at: str | None = None,
                append: bool = False) -> None:
        self._writable(tid)
        if opens_at is not None and opens_at not in self.workflow.statuses:
            raise TaskError(f"unknown status {opens_at!r}")
        with self.db:
            if text is None:
                self.db.execute("DELETE FROM sections WHERE task=? AND name=?", (tid, name))
                self._log(tid, "section_removed", name=name)
                return
            old = self.db.execute("SELECT text, opens_at, pos FROM sections WHERE task=? AND name=?",
                                  (tid, name)).fetchone()
            if old is not None and append:
                text = old["text"].rstrip("\n") + "\n\n" + text
            pos = old["pos"] if old else (self.db.execute("SELECT COALESCE(MAX(pos), 0) + 1 FROM sections WHERE task=?",
                                                          (tid,)).fetchone()[0])
            opens = opens_at if opens_at is not None else (old["opens_at"] if old else None)
            self.db.execute("INSERT OR REPLACE INTO sections VALUES (?,?,?,?,?)", (tid, name, text, opens, pos))
            self._log(tid, "section_set", name=name, opens_at=opens, append=append)

    def finding(self, tid: int, text: str) -> int:
        self._writable(tid)
        with self.db:
            fid = self.db.execute("INSERT INTO findings (task, text, time) VALUES (?,?,?)",
                                  (tid, text, now())).lastrowid
            self._log(tid, "finding_added", id=fid)
        return fid

    def check_close(self, tid: int, chain: int) -> None:
        """Refuses unless backlog item `tid`, still lying there, may be closed into task `chain`."""
        self._writable(tid)
        if not self.is_backlog(tid):
            raise TaskError(f"task {tid} is not a backlog item")
        status = self._get(tid)["status"]
        if status != START:
            raise TaskError(f"backlog item {tid} is {status}, not lying there any more")
        self._check_chain(chain)

    def _check_chain(self, chain) -> None:
        """What a backlog item may be closed into: a task, not an item, not dropped."""
        end = self._get(chain)
        if self.is_backlog(chain):
            raise TaskError(f"task {chain} is a backlog item, not a chain")
        if end["status"] == "dropped":
            raise TaskError(f"chain {chain} is dropped")

    def check_reopen(self, tid: int) -> None:
        self._writable(tid)
        if not self.is_backlog(tid) or self._get(tid)["status"] != CLOSED:
            raise TaskError(f"task {tid} is not a closed backlog item")

    def status_of(self, tid: int) -> str | None:
        """The status of a task this caller sees, else None."""
        try:
            return self._get(tid)["status"]
        except TaskError:
            return None

    # --- reading ---

    def reached(self, tid: int) -> set[str]:
        """Statuses the task has been in, now or before."""
        out = {START, self._get(tid)["status"]}
        for (data,) in self.db.execute("SELECT data FROM log WHERE task=? AND event='moved'", (tid,)):
            out.add(json.loads(data)["new"])
        return out

    def times(self, tid: int) -> dict[str, float]:
        """Seconds spent in each status, the current one counted up to now."""
        row = self._get(tid)
        moves = [json.loads(d) | {"time": t} for t, d in
                 self.db.execute("SELECT time, data FROM log WHERE task=? AND event='moved' ORDER BY id", (tid,))]
        out: dict[str, float] = {}
        status, since = START, row["created"]
        for m in moves + [{"new": None, "time": now()}]:
            spent = (datetime.fromisoformat(m["time"]) - datetime.fromisoformat(since)).total_seconds()
            out[status] = out.get(status, 0) + spent
            status, since = m["new"], m["time"]
        return out

    def get(self, tid: int, all_sections: bool = False) -> dict:
        row = self._get(tid)
        all_sections = all_sections and self.scope is None  # a task run sees a section once it opens
        q = lambda sql: [r[0] for r in self.db.execute(sql, (tid,))]  # noqa: E731
        reached = self.reached(tid)
        sections = [{"name": r["name"], "text": r["text"], "opens_at": r["opens_at"]} for r in
                    self.db.execute("SELECT * FROM sections WHERE task=? ORDER BY pos", (tid,))
                    if all_sections or r["opens_at"] is None or r["opens_at"] in reached]
        vis = self.visible()
        return {
            "id": tid, "type": row["type"], "title": row["title"], "status": row["status"],
            "backlog": self.is_backlog(tid),
            "created": row["created"], "updated": row["updated"], "origin": row["origin"],
            "labels": q("SELECT label FROM labels WHERE task=? ORDER BY label"),
            "areas": q("SELECT area FROM areas WHERE task=? ORDER BY area"),
            "deps": q("SELECT on_task FROM deps WHERE task=? ORDER BY on_task"),
            "dependents": [d for d in q("SELECT task FROM deps WHERE on_task=? ORDER BY task")
                           if vis is None or d in vis],
            "fields": {r["key"]: json.loads(r["value"]) for r in
                       self.db.execute("SELECT key, value FROM fields WHERE task=? ORDER BY key", (tid,))},
            "sections": sections,
            "findings": [dict(r) for r in self.db.execute("SELECT id, text, time FROM findings WHERE task=? ORDER BY id",
                                                          (tid,))],
            "times": self.times(tid),
        }

    def ids(self) -> list[int]:
        vis = self.visible()
        return [r[0] for r in self.db.execute("SELECT id FROM tasks ORDER BY id") if vis is None or r[0] in vis]

    def ready(self, tid: int) -> bool:
        """Open, and everything it depends on is done."""
        if self._get(tid)["status"] != POOL or self.is_backlog(tid):
            return False
        return all(r[0] == "done" for r in self.db.execute(
            "SELECT t.status FROM deps d JOIN tasks t ON t.id = d.on_task WHERE d.task=?", (tid,)))

    def find(self, statuses=(), labels=(), types=(), areas=(), text: str = "", ready: bool = False,
             depends_on: int | None = None) -> list[dict]:
        out = []
        for tid in self.ids():
            t = self.get(tid, all_sections=True)
            if statuses and t["status"] not in statuses or types and t["type"] not in types:
                continue
            if any(x not in t["labels"] for x in labels) or any(x not in t["areas"] for x in areas):
                continue
            if depends_on is not None and depends_on not in t["deps"]:
                continue
            if ready and not self.ready(tid):
                continue
            hay = " ".join([t["title"], *(s["text"] for s in t["sections"]), *(f["text"] for f in t["findings"])])
            if text and text.lower() not in hay.lower():
                continue
            out.append(t)
        return out

    def log(self, tid: int) -> list[dict]:
        self._get(tid)
        return [{"time": r["time"], "event": r["event"], **json.loads(r["data"])}
                for r in self.db.execute("SELECT * FROM log WHERE task=? ORDER BY id", (tid,))]

    # --- export / import: JSONL, one task per line with its full state and log ---

    def export(self) -> list[dict]:
        out = []
        for tid in self.ids():
            t = self.get(tid, all_sections=True)
            t.pop("times")
            t.pop("dependents")
            t["log"] = self.log(tid)
            out.append(t)
        return out

    def import_(self, records: list[dict]) -> dict[int, int]:
        """Adds the records as new tasks; returns old id -> new id. Dependencies are remapped."""
        if self.scope is not None:
            raise TaskError("import is not done from inside a task run")
        ids: dict[int, int] = {}
        with self.db:
            for r in records:
                ids[r["id"]] = self.db.execute(
                    "INSERT INTO tasks (type, title, status, created, updated) VALUES (?,?,?,?,?)",
                    (r.get("type", "task"), r["title"], r.get("status", START), r.get("created", now()),
                     r.get("updated", now()))).lastrowid
            for r in records:
                tid = ids[r["id"]]
                self.db.executemany("INSERT OR IGNORE INTO labels VALUES (?,?)", [(tid, x) for x in r.get("labels", [])])
                self.db.executemany("INSERT OR IGNORE INTO areas VALUES (?,?)", [(tid, x) for x in r.get("areas", [])])
                self.db.executemany("INSERT OR IGNORE INTO deps VALUES (?,?)",
                                    [(tid, ids[d]) for d in r.get("deps", []) if d in ids])
                self.db.executemany("INSERT OR REPLACE INTO fields VALUES (?,?,?)",
                                    [(tid, k, json.dumps(v, ensure_ascii=False)) for k, v in r.get("fields", {}).items()])
                self.db.executemany("INSERT OR REPLACE INTO sections VALUES (?,?,?,?,?)",
                                    [(tid, s["name"], s["text"], s.get("opens_at"), i)
                                     for i, s in enumerate(r.get("sections", []), 1)])
                self.db.executemany("INSERT INTO findings (task, text, time) VALUES (?,?,?)",
                                    [(tid, f["text"], f.get("time", now())) for f in r.get("findings", [])])
                for e in r.get("log", []):
                    e = dict(e)
                    self.db.execute("INSERT INTO log (task, time, event, data) VALUES (?,?,?,?)",
                                    (tid, e.pop("time", now()), e.pop("event", "?"), json.dumps(e, ensure_ascii=False)))
                self._log(tid, "imported", old_id=r["id"])
        return ids
