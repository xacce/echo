"""The task store: one SQLite database per clone, the clone store `tasks` (shared by every worktree, never in git).

A task has an id, a type, a title, a status, labels, areas, fields (key -> JSON value), sections (name -> text,
optionally opening at a status), dependencies, findings and a log of every change. A released task is the root of a
chain: it and everything it depends on, and what joined a dynamic chain later; a static chain takes no new tasks or
links until its root is done. A chain can be suspended: the runner starts nothing of it, statuses stay as they are.
A chain can be synced with dev on request: it is suspended for a task of the type `sync` (from a workflow unit) and
resumes when that task's workflow says it is synced, unless it was suspended by hand before.
A task the runner runs is handed in, not done, when its agent moves it to done: it stays in `work` with the hand-in
recorded until the runner's `finish` of its type passed, then the runner moves it to done. An agent of a run that is
over (stopped, ended) changes nothing any more.
Statuses, moves and task types come from the points `tasks:workflow` and `tasks:types` (see Workflow).
A backlog item is a task labelled `backlog`: it takes no dependencies, is never released, opened or taken by the
runner, and is closed into a chain (status `closed`, field `closed_by`) or dropped.
Exclusion keys (exclusion.py): tasks and chains that never run at the same time; a task hands its keys
over to a task depending on it with the same key.
Runs (runs.py): the runner's ledger (the one runner, its runs, events and retry deadlines) is in this database too: one
owner, so the hand-in, the guard against an ended run and the exclusion read it as tasks' own.
"""
import hashlib
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field as _field
from datetime import datetime, timezone
from pathlib import Path

from . import exclusion as excl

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
CREATE TABLE IF NOT EXISTS chains (root INTEGER PRIMARY KEY, mode TEXT NOT NULL, released TEXT NOT NULL, build TEXT);
CREATE TABLE IF NOT EXISTS suspended (root INTEGER PRIMARY KEY, time TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS joined (task INTEGER NOT NULL, root INTEGER NOT NULL, PRIMARY KEY (task, root));
CREATE TABLE IF NOT EXISTS syncs (root INTEGER PRIMARY KEY, task INTEGER NOT NULL, held INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS handins (task INTEGER PRIMARY KEY, run INTEGER NOT NULL, time TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chain_keys (root INTEGER NOT NULL, key TEXT NOT NULL, PRIMARY KEY (root, key));
CREATE TABLE IF NOT EXISTS task_keys (key TEXT PRIMARY KEY, task INTEGER NOT NULL, digest TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runner (id INTEGER PRIMARY KEY CHECK (id = 1), pid INTEGER, host TEXT, started TEXT,
    heartbeat TEXT, threads INTEGER, stop INTEGER NOT NULL DEFAULT 0, events INTEGER);
CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, task INTEGER NOT NULL, backend TEXT, model TEXT,
    session TEXT, chat TEXT, log TEXT, cwd TEXT, pid INTEGER, started TEXT NOT NULL, ended TEXT, code INTEGER,
    state TEXT NOT NULL, note TEXT, finish TEXT, finish_started TEXT, spend TEXT, build TEXT, request TEXT);
CREATE TABLE IF NOT EXISTS runner_events (id INTEGER PRIMARY KEY, time TEXT NOT NULL, task INTEGER, run INTEGER,
    event TEXT NOT NULL, data TEXT NOT NULL);
"""
START = "draft"  # a new task; outside the runner's pool
POOL = "open"  # a task the runner may take once its dependencies are done
SCOPE_ENV = "ECHO_TASK_SCOPE"  # set by whoever runs an agent on one task: it reads what concerns that task and
# changes only that task and the tasks it made (see Store.own/listed/readable)
RUN_ENV = "ECHO_TASK_RUN"  # set by the runner with the scope: the run (its `runs` table) the agent belongs to
BRANCH_ENV = "ECHO_TASK_BRANCH"  # set by a workflow's prepare env (the runner hands it to the agent): the work's branch
MODES = ("static", "dynamic")  # a chain's plan is fixed once released, or may grow
FINISHED = ("done", "dropped")  # a chain whose root is here holds nothing any more
CANDIDATE_STATUSES = ("work", "repeat", "blocked")  # and `open`: the statuses a status view may show a task in
BACKLOG = "backlog"  # the label of a backlog item: a draft with no chain, no dependencies; it lies there until sorted out
CLOSED = "closed"  # a backlog item that went into a chain: only `backlog close` moves a task here
CLOSED_BY = "closed_by"  # the field of a closed backlog item: the id of the chain it went into
GONE = (CLOSED, *FINISHED)  # a backlog item here is no longer lying there
PRIORITY_STEP = 1.5  # one point of priority multiplies the chance of its level by this
PRIORITY_LIMIT = 10  # a priority is an integer within +-this, so the weakest level still has 1/57 of the strongest
SYNC = "sync"  # the task type that pulls dev into a suspended chain; a workflow unit gives it its steps
SYNC_OF = "sync_of"  # the field of a sync task: the root of the chain it syncs


def priority_problem(value) -> str | None:
    """Why `value` is no priority (an integer within +-PRIORITY_LIMIT); None when it is one."""
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) <= PRIORITY_LIMIT:
        return None
    return (f"priority must be an integer from -{PRIORITY_LIMIT} to {PRIORITY_LIMIT}, "
            f"got {json.dumps(value, ensure_ascii=False)}")


def priority_of(fields: dict) -> int:
    """The task's priority: the field `priority`, 0 when absent or not a priority (an old or imported value)."""
    p = fields.get("priority", 0)
    return 0 if priority_problem(p) else p


def priority_weight(priority: int) -> float:
    """The chance of a priority level among the ready tasks: PRIORITY_STEP ** priority."""
    return PRIORITY_STEP ** priority


REMOVED = {"tier", "agent", "model", "effort", "fallback"}
FILTERS = ("agent_tags", "model_tag")


def selection(fields: dict, *, required=True) -> dict:
    """Only tagged instances can be requested without a model (a unit command)."""
    for key in sorted(fields.keys() & REMOVED):
        check_field(key, fields[key])
    result = {k: fields[k] for k in FILTERS if k in fields}
    for key, value in result.items():
        check_field(key, value)
    if required and not result.get("model_tag") and not result.get("agent_tags"):
        raise TaskError("give --model-tag TAG (or --agent-tag TAG for a modelless command)")
    if required:
        result.setdefault("agent_tags", [])
    return result


def check_field(key: str, value) -> None:
    if key in REMOVED:
        raise TaskError(f"{key} was removed, use agent_tags and model_tag")
    if key == "agent_tags" and (not isinstance(value, list) or len(value) > 32
                                or any(not isinstance(v, str) or not v.strip() for v in value)):
        raise TaskError("agent_tags must be a list of up to 32 non-empty strings")
    if key == "model_tag" and (not isinstance(value, str) or not value.strip()):
        raise TaskError("model_tag must be a non-empty string")
    problem = priority_problem(value) if key == "priority" else excl.keys_problem(value) if key == "exclusive" else None
    if problem:
        raise TaskError(problem)


class TaskError(Exception):
    pass


class KeyTaken(TaskError):
    """`add` with a key a task was made with already, asking for the same task: that task."""

    def __init__(self, tid: int):
        super().__init__(f"task {tid} was made with this key")
        self.tid = tid


@dataclass
class NewTask:
    """A task as `add` makes it (labels, areas and fields normalized, the origin its maker's scope): its rows, and
    what an add key's digest is taken of."""
    title: str
    type: str = "task"
    origin: int | None = None
    labels: list = _field(default_factory=list)
    areas: list = _field(default_factory=list)
    deps: list = _field(default_factory=list)
    fields: dict = _field(default_factory=dict)
    description: str | None = None

    def digest(self) -> str:
        doc = {"title": self.title, "type": self.type, "origin": self.origin, "labels": sorted(set(self.labels)),
               "areas": sorted(set(self.areas)), "deps": sorted(set(self.deps)), "fields": self.fields,
               "description": self.description}
        return hashlib.sha256(json.dumps(doc, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


ADD_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$")


def check_add_key(key) -> None:
    if not (isinstance(key, str) and ADD_KEY_RE.match(key)):
        raise TaskError(f"an add key is letters, digits, . _ : - (at most 200, starting with a letter or digit), "
                        f"not {key!r}")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Workflow:
    """Statuses, allowed moves and task types, from the points `tasks:workflow` and `tasks:types` of the set.

    `tasks:workflow` values: {"statuses": [...], "moves": [[from, to]], "work_fields": [...], "merge_fields": [...]};
    `*` as `from` means any status. Every unit's statuses and moves add up; tasks gives the base ones.
    `tasks:types` values, one per type: {"type", "command", "agent_tags", "model_tag", "exclusive", "hand_in",
    "step", "stage", "card", "role"}. `command`: a command of the contributing unit that runs the type's steps
    (`types` maps the type to `<unit>:<command>`). Selection defaults are copied onto new tasks. `exclusive`: the exclusion keys its
    tasks hold (a task's own field `exclusive` adds to them). `hand_in`: its finish knows the hand-in: its agent's
    move to done in a runner run hands the task in, done when the finish passed; any other type is moved to done by
    its agent, then its finish runs (a finish gated on the status done would pass a hand-in in work).

    How the status view reads a type: `step` (the plain word of its step), `stage` (work|dev|staging), `card` (the
    contributing unit reports this type's card itself), `role` (pr-into-dev|merge); `work_fields` and
    `merge_fields` (the fields by which a step names its work and a root its merge task). Contributions come in the
    set's order (tasks first, local last): a later one's fields are tried before an earlier one's. A type given by
    two contributions is an error of the set."""

    def __init__(self, api):
        self.statuses: list[str] = []
        self.moves: set[tuple[str, str]] = set()
        self.known: dict[str, str] = {}  # every type a contribution names -> the contribution
        self.types: dict[str, str] = {}
        self.defaults: dict[str, dict] = {}
        self.mechanical_tags: dict[str, str] = {}
        self.hand_in: set[str] = set()
        self.exclusive: dict[str, list[str]] = {}
        self.status_steps: dict[str, str] = {}
        self.status_stages: dict[str, str] = {}
        self.status_cards: dict[str, str] = {}
        self.status_work_fields: list[str] = []
        self.status_merge_fields: list[str] = []
        self.status_roles: dict[str, str] = {}
        for _cid, d in api.point("tasks:workflow").values():
            for s in d.get("statuses", []):
                if s not in self.statuses:
                    self.statuses.append(s)
            self.moves |= {(a, b) for a, b in d.get("moves", [])}
            for key, into in (("work_fields", self.status_work_fields), ("merge_fields", self.status_merge_fields)):
                for name in reversed(d.get(key, [])):  # a later contribution's fields come first
                    if name in into:
                        into.remove(name)
                    into.insert(0, name)
        for cid, d in api.point("tasks:types").values():
            type_, unit = d["type"], cid.split(":", 1)[0]
            if type_ in self.known:
                raise TaskError(f"task type {type_!r} is given by {self.known[type_]} and {cid}: one unit owns a type")
            self.known[type_] = cid
            if d.get("command"):
                self.types[type_] = f"{unit}:{d['command']}"
                if d.get("mechanical_tag"):
                    self.mechanical_tags[type_] = d["mechanical_tag"]
            self.defaults[type_] = selection(d, required=False)
            if d.get("hand_in"):
                self.hand_in.add(type_)
            for k in d.get("exclusive", []):
                if excl.key_problem(k):
                    raise TaskError(f"exclusive of {type_!r} ({cid}): {excl.key_problem(k)}")
                if k not in self.exclusive.setdefault(type_, []):
                    self.exclusive[type_].append(k)
            for key, into in (("step", self.status_steps), ("stage", self.status_stages), ("role", self.status_roles)):
                if d.get(key):
                    into[type_] = d[key]
            if d.get("card"):
                self.status_cards[type_] = unit
        if START not in self.statuses or POOL not in self.statuses:
            raise TaskError(f"no status {START!r} or {POOL!r}: `tasks:workflow` lost the tasks unit's own statuses "
                            "(a local `disable`?)")

        for type_, tags in api.of("tasks").settings["type_tags"].items():
            self.defaults.setdefault(type_, {}).update(tags)

    def check(self, old: str, new: str) -> None:
        if new not in self.statuses:
            raise TaskError(f"unknown status {new!r}; statuses: {', '.join(self.statuses)}")
        if old == new:
            return
        if (old, new) not in self.moves and ("*", new) not in self.moves:
            allowed = sorted(b for a, b in self.moves if a in (old, "*") and b != old)
            raise TaskError(f"cannot move from {old!r} to {new!r}; from {old!r}: {', '.join(allowed) or 'nothing'}")


class Store:
    def __init__(self, api, readonly: bool = False, scoped: bool = True):
        """The tasks of the clone (store `tasks`), as `api`'s unit sees them: tasks' own or a unit that requires it.
        `readonly`: open the database without creating or writing anything (a status reporter: no schema, no WAL, a
        short busy timeout); `exists` says whether there is one. `scoped`: a task run sees only its own task
        (`ECHO_TASK_SCOPE`); a person's view passes False. `close()` when done."""
        self.api = api = api.of("tasks")
        self.workflow = Workflow(api)  # first: a set whose units clash opens no database
        self.readonly = readonly
        self.path = path = api.store("tasks").path / "tasks.db"
        if readonly:
            self.db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=2) if path.exists() else None
            if self.db is not None and not self._made():
                self.close()  # a writer is only making it: no store yet
        else:
            self.db = sqlite3.connect(path, timeout=30)
            self.db.execute("PRAGMA journal_mode=WAL")
            # A new database's tables come in one transaction: a reader beside it sees none of them or all.
            self.db.executescript(SCHEMA if self._made() else f"BEGIN IMMEDIATE;{SCHEMA}COMMIT;")
        if self.db is not None:
            self.db.row_factory = sqlite3.Row
        scope = os.environ.get(SCOPE_ENV) if scoped else None
        self.scope = int(scope) if scope else None
        run = os.environ.get(RUN_ENV)
        self.run = int(run) if run else None

    def _made(self) -> bool:
        return self.db.execute("SELECT 1 FROM sqlite_master WHERE name='tasks'").fetchone() is not None

    @property
    def exists(self) -> bool:
        return self.db is not None

    def close(self) -> None:
        if self.db is not None:
            self.db.close()
            self.db = None

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @contextmanager
    def _writing(self):
        """One write transaction taken at its start (BEGIN IMMEDIATE): what it reads stays as read until it commits,
        so its checks hold for its writes; any failure inside writes nothing."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield

    # --- scope: an agent run on one task changes only that task and the tasks it made; it reads those, what they
    # depend on, what those made in turn, and any backlog item by id or through `list --backlog` ---

    def own(self) -> set[int] | None:
        """What the run may change: its task and the tasks that task made; None outside a task run."""
        if self.scope is None:
            return None
        return {self.scope, *(r[0] for r in self.db.execute("SELECT id FROM tasks WHERE origin=?", (self.scope,)))}

    def listed(self) -> set[int] | None:
        """What `list` and `export` show the run: its own tasks, everything those depend on, every task any of
        them made (however deep), and for a sync task the chain it syncs (field `sync_of`: its tasks' branches are
        what it merges). The backlog is not here: it is read on purpose, `list --backlog` or `show`."""
        own = self.own()
        if own is None:
            return None
        seen, todo = set(), list(own)
        row = self.db.execute("SELECT value FROM fields WHERE task=? AND key=?", (self.scope, SYNC_OF)).fetchone()
        if row is not None:
            todo += self.members(int(json.loads(row[0])))
        while todo:
            t = todo.pop()
            if t not in seen:
                seen.add(t)
                todo += [r[0] for r in self.db.execute(  # what it waits for and what it made
                    "SELECT on_task FROM deps WHERE task=? UNION SELECT id FROM tasks WHERE origin=?", (t, t))]
        return seen

    def readable(self) -> set[int] | None:
        """What the run may read: `listed()` and every backlog item (closed ones too, so `show` reads them).
        Changing is `own()` alone: `readable` is wider than `own` on purpose."""
        listed = self.listed()
        if listed is None:
            return None
        return listed | {r[0] for r in self.db.execute("SELECT task FROM labels WHERE label=?", (BACKLOG,))}

    def _get(self, tid: int) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        vis = self.readable()
        if row is None or vis is not None and tid not in vis:
            raise TaskError(f"no task {tid}")
        return row

    def _writable(self, tid: int) -> sqlite3.Row:
        row = self._get(tid)
        if self.scope is not None and tid not in self.own():
            raise TaskError(f"task {tid}: you work on task {self.scope}; only it and the tasks you made can be changed")
        self._live()
        return row

    # --- runs: an agent the runner started carries its run; once the run is over the agent changes nothing ---

    def _run_row(self) -> sqlite3.Row | None:
        """The caller's run (RUN_ENV) in `runs` (runs.py); None without one."""
        if self.run is None:
            return None
        return self.db.execute("SELECT task, ended, state, cwd FROM runs WHERE id=?", (self.run,)).fetchone()

    def _live(self) -> None:
        """Refuses a change from an agent whose run is over: one that outlived the runner's stop or its kill."""
        row = self._run_row()
        if row is not None and row["ended"] is not None:
            raise TaskError(f"run {self.run} of task {row['task']} is over ({row['state']}): this process changes no "
                            "task any more; the runner continues the task in a run of its own")

    def hands_in(self, tid: int, status: str) -> bool:
        """Whether moving `tid` to `status` is a hand-in: done, asked by the agent of the task's open run, the task of
        a type in `hand_in` (Workflow)."""
        if status != "done" or self._get(tid)["type"] not in self.workflow.hand_in:
            return False
        row = self._run_row()
        return row is not None and row["task"] == tid and row["ended"] is None

    def hand_in(self, tid: int, reason: str = "") -> str:
        """Records the agent's move to done: the task stays in work until the runner's finish of its type passed.
        Returns the status (work)."""
        old = self.check_move(tid, "done")
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO handins VALUES (?,?,?)", (tid, self.run, now()))
            self._log(tid, "handed_in", run=self.run, reason=reason)
        return old

    def handed_in(self, tid: int) -> dict | None:
        """The task's hand-in waiting for its finish: {run, time}; None when there is none."""
        row = self.db.execute("SELECT run, time FROM handins WHERE task=?", (tid,)).fetchone()
        return dict(row) if row else None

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

    def live_chains(self) -> list[int]:
        """Roots of the chains still going: released, and the root is not done or dropped."""
        return [r[0] for r in self.db.execute(
            "SELECT c.root FROM chains c JOIN tasks t ON t.id = c.root "
            f"WHERE t.status NOT IN ({','.join('?' * len(FINISHED))}) ORDER BY c.root", FINISHED)]

    def chain_roots(self, tid: int, live: bool = True) -> list[int]:
        """The chains `tid` belongs to: the one it heads and every other one that holds it - those going, or with
        live=False every chain released with a root, closed ones too (the chains table, deps and joined stay
        recorded, so which released chain a task was in is a fact, not a guess)."""
        self._get(tid)
        roots = self.live_chains() if live else [r[0] for r in self.db.execute("SELECT root FROM chains ORDER BY root")]
        return sorted(root for root in roots if tid in self.members(root))

    def knows(self, tid: int) -> bool:
        """Whether this clone's store holds a task of this id (whatever the caller may read)."""
        return self.db.execute("SELECT 1 FROM tasks WHERE id=?", (tid,)).fetchone() is not None

    def chain_branches(self, tid: int) -> list[str]:
        """The branches of the chains the task is labelled for: the label `chain:<name>` names the branch
        `chain/<name>` (plan-tasks' convention: a task's branch is cut from its chain's)."""
        return sorted({f"chain/{label.split(':', 1)[1]}"
                       for (label,) in self.db.execute("SELECT label FROM labels WHERE task=?", (tid,))
                       if label.startswith("chain:") and label.split(":", 1)[1]})

    def work_context(self, tid: int) -> dict:
        """The task as a unit that links something to it at a hand-in reads it, and the payload of `tasks:handed-in`:
        its id, type, title and status, its areas, the roots of every released chain that holds it (closed ones too:
        the chains table, deps and joined stay recorded), the branches its `chain:<name>` labels name, its hand-in, and
        where the work was: `folder` (the cwd the run was started in, when a run is asking) and `branch` (the branch a
        workflow's prepare env named, BRANCH_ENV). No task field is read: a broken one breaks nothing here."""
        row = self._get(tid)
        q = lambda sql: [r[0] for r in self.db.execute(sql, (tid,))]  # noqa: E731
        run = self._run_row()
        folder = run["cwd"] if run is not None and run["task"] == tid and run["cwd"] else None
        return {"id": tid, "type": row["type"], "title": row["title"], "status": row["status"],
                "areas": q("SELECT area FROM areas WHERE task=? ORDER BY area"),
                "roots": self.chain_roots(tid, live=False),
                "chain_branches": self.chain_branches(tid),
                "folder": folder, "branch": os.environ.get(BRANCH_ENV) or None,
                "handed_in": self.handed_in(tid)}

    def suspend(self, tid: int, on: bool) -> tuple[int, bool]:
        """Suspends (or resumes) the chain `tid` heads or belongs to; returns its root and whether anything changed.
        The runner starts no task and no next step of a suspended chain; nothing else changes. A chain suspended for a
        sync stays out until it is synced: suspend keeps it suspended after the sync, resume lets it go on then."""
        root = self.chain_root(tid, "suspend" if on else "resume")
        if self.scope is not None:
            raise TaskError(f"chain {root} is suspended or resumed by the user, not from a task run")
        with self.db:
            sync = self.db.execute("SELECT held FROM syncs WHERE root=?", (root,)).fetchone()
            if sync is None:
                return root, self._set_suspended(root, on)
            # suspended for a sync: the chain stays out until it is synced; this only says what happens after
            if bool(sync["held"]) == on:
                return root, False
            self.db.execute("UPDATE syncs SET held=? WHERE root=?", (int(on), root))
            self._log(root, "chain_sync_held" if on else "chain_sync_resumes")
        return root, True

    def chain_root(self, tid: int, word: str) -> int:
        """The one chain going that `tid` heads or belongs to; refused when none or several."""
        roots = self.chain_roots(tid)
        if not roots:
            raise TaskError(self._no_chain(tid, word))
        if len(roots) > 1:
            raise TaskError(f"task {tid} is in several chains ({', '.join('#' + str(r) for r in roots)}); "
                            f"name the root of the one to {word}")
        return roots[0]

    def syncs(self) -> dict[int, int]:
        """The chains being synced: root -> its sync task. A read-only view of a database from before syncs existed
        (a first status after the upgrade) has no table: nothing is being synced. A writable store raises."""
        try:
            return {r[0]: r[1] for r in self.db.execute("SELECT root, task FROM syncs ORDER BY root")}
        except sqlite3.OperationalError as e:
            if not (self.readonly and self.absent(e, "syncs")):
                raise
            return {}

    def check_sync(self, tid: int) -> int:
        """The root of the chain to sync, after checking it can be: one chain going, no sync of it going, a workflow
        that knows the type `sync`, asked by the user."""
        if self.scope is not None:  # first: a task run may not even see the chain
            raise TaskError("a chain is synced on the user's word, not from a task run")
        root = self.chain_root(tid, "sync")
        if SYNC not in self.workflow.types:
            raise TaskError(f"no workflow gives the task type {SYNC!r} its steps (matt-flow does): no unit of the "
                            "set contributes it to `tasks:types`")
        going = self.syncs().get(root)
        if going is not None:
            raise TaskError(f"chain {root} is being synced by task {going}; it resumes when that is done")
        return root

    def start_sync(self, root: int, task: int) -> bool:
        """Suspends the chain for the sync task `task`; returns whether it was suspended by hand before (then it stays
        suspended after the sync)."""
        with self.db:
            held = self.db.execute("SELECT 1 FROM suspended WHERE root=?", (root,)).fetchone() is not None
            self._set_suspended(root, True)
            self.db.execute("INSERT INTO syncs VALUES (?,?,?)", (root, task, int(held)))
            self._log(root, "chain_sync", task=task, held=held)
        return held

    def synced(self, tid: int) -> tuple[int, bool]:
        """The sync of the chain `tid` heads or belongs to is over: the chain resumes unless it was suspended by hand
        (before or during the sync). Returns the root and whether it stays suspended."""
        if self.scope is not None:  # first: the sync task's run does not see the chain it syncs
            raise TaskError("a chain is marked synced by its sync task's workflow, not from a task run")
        root = self.chain_root(tid, "mark synced")
        with self.db:
            sync = self.db.execute("SELECT task, held FROM syncs WHERE root=?", (root,)).fetchone()
            if sync is None:
                raise TaskError(f"chain {root} is not being synced")
            status = self._get(sync["task"])["status"]
            if status != "done":  # its merge may be under way: the chain must not run on it
                raise TaskError(f"chain {root} is being synced by task {sync['task']}, which is {status}: it is "
                                "marked synced when that is done. To give the sync up: `move "
                                f"{sync['task']} dropped --reason \"...\"` (the chain stays suspended), then "
                                f"`chain {root} resume`")
            self.db.execute("DELETE FROM syncs WHERE root=?", (root,))
            if not sync["held"]:
                self._set_suspended(root, False)
            self._log(root, "chain_synced", task=sync["task"], held=bool(sync["held"]))
        return root, bool(sync["held"])

    def _set_suspended(self, root: int, on: bool) -> bool:
        was = self.db.execute("SELECT 1 FROM suspended WHERE root=?", (root,)).fetchone() is not None
        if was == on:
            return False
        if on:
            self.db.execute("INSERT INTO suspended VALUES (?,?)", (root, now()))
        else:
            self.db.execute("DELETE FROM suspended WHERE root=?", (root,))
        self._log(root, "chain_suspended" if on else "chain_resumed")
        return True

    # --- exclusion keys: tasks and chains that never run at the same time ---

    def exclusion(self) -> excl.Exclusion:
        """Who holds which key now and who waits, read from the store (a restarted runner sees the same)."""
        return excl.build(self)

    def exclusive(self, tid: int, keys: list[str], remove: bool = False, root: int | None = None) -> dict:
        """Keys of the chain `tid` heads or belongs to (a task not released yet: the chain it will head). `remove`:
        the keys go (all when none named). `root`: the chain's root, given (`release ID --exclusive`). Returns what
        the chain declares then. Tasks in a row holding a key together need no chain: each task's own keys are handed
        over to the next one with the same key."""
        self._check_chain_keys(keys)
        root = self.exclusive_root(tid) if root is None else root
        self._get(root)
        if not remove and not keys:
            raise TaskError("name the keys: `chain ID exclusive KEY...`")
        with self.db:
            self._chain_keys(root, keys, remove)
        return self.exclusive_of(root)

    def _check_chain_keys(self, keys) -> None:
        if self.scope is not None:
            raise TaskError("a chain's exclusion keys are the user's call, not set from a task run")
        for k in keys:
            if excl.key_problem(k):
                raise TaskError(excl.key_problem(k))

    def _chain_keys(self, root: int, keys, remove: bool = False) -> None:
        """exclusive's rows, inside the caller's transaction."""
        if not remove:
            self.db.executemany("INSERT OR IGNORE INTO chain_keys VALUES (?,?)", [(root, k) for k in keys])
        else:
            self.db.executemany("DELETE FROM chain_keys WHERE root=? AND key=?", [(root, k) for k in keys])
            if not keys:
                self.db.execute("DELETE FROM chain_keys WHERE root=?", (root,))
        self._log(root, "chain_exclusive", keys=list(keys), remove=remove)

    def exclusive_root(self, tid: int) -> int:
        """The root of the chain whose keys `chain ID exclusive` reads or sets for `tid`: the chain going it heads or
        belongs to, else `tid` itself while nothing depends on it (it will head its own chain when released).
        Refused when it is in several chains, or when it is in none and another task depends on it: it heads no
        chain, so keys under it would count for nothing."""
        roots = self.chain_roots(tid)
        if len(roots) > 1:
            raise TaskError(f"task {tid} is in several chains ({', '.join('#' + str(r) for r in roots)}); "
                            "name the root of the one meant")
        if roots:
            return roots[0]
        dependents = [r[0] for r in self.db.execute("SELECT task FROM deps WHERE on_task=? ORDER BY task", (tid,))]
        if dependents:
            raise TaskError(f"task {tid} heads no chain: {', '.join('#' + str(d) for d in dependents)} depend on it. "
                            "Name the task the chain is released with (the one nothing depends on), or give the task "
                            f"its own keys: `python _echo/client/echo.py tasks field {tid} exclusive KEY`")
        return tid

    def exclusive_of(self, root: int) -> dict:
        """The keys the chain headed by `root` declares."""
        return {"root": root, "keys": [r[0] for r in self.db.execute(
            "SELECT key FROM chain_keys WHERE root=? ORDER BY key", (root,))]}

    def mark_started(self, tid: int, run: int) -> None:
        """The runner started a session of the task: its exclusion keys are held from the first one on."""
        with self.db:
            self._log(tid, "started", run=run)

    @staticmethod
    def absent(error: Exception, *tables: str) -> bool:
        """The error is exactly a table this older database has not made yet (`no such table: joined`), never a
        failed read of one that exists: a wrong column is a fault to raise, not to read as empty."""
        text = str(error)
        return "no such table" in text and any(f"no such table: {t}" in text for t in tables)

    def members(self, root: int) -> set[int]:
        """The tasks of the chain: the root, what it depends on, and what joined it while it was dynamic. A read-only
        view of a database written before `joined` existed (a first status after the upgrade) has no such table:
        nothing joined then. A writable store raises: scheduling must not guess over a broken read."""
        try:
            joined = {r[0] for r in self.db.execute("SELECT task FROM joined WHERE root=?", (root,))}
        except sqlite3.OperationalError as e:
            if not (self.readonly and self.absent(e, "joined")):
                raise
            joined = set()
        return {root} | self._ancestors(root) | joined

    def _no_chain(self, tid: int, word: str) -> str:
        """Why there is no chain to suspend or resume for `tid`."""
        live = set(self.live_chains())
        done = [(root, self._get(root)["status"]) for (root,) in self.db.execute("SELECT root FROM chains ORDER BY root")
                if root not in live and tid in self.members(root)]
        if done:
            root, status = done[-1]
            return (f"chain #{root} is finished (its root is {status}): nothing to {word}. "
                    f"Task {tid} belongs to no chain going.")
        return (f"task {tid} is in no chain going: it was not released, so nothing to {word}"
                + ("; `release ID --suspended` releases a chain and keeps it out" if word == "suspend" else ""))

    def suspended(self) -> dict[int, set[int]]:
        """The chains going that are suspended: root -> every task of the chain (the root and what it depends on). A
        read-only view of a database from before suspension existed has no table: none. A writable store raises."""
        try:
            roots = [r[0] for r in self.db.execute("SELECT root FROM suspended ORDER BY root")]
        except sqlite3.OperationalError as e:
            if not (self.readonly and self.absent(e, "suspended")):
                raise
            return {}
        if not roots:
            return {}
        live = set(self.live_chains())
        return {root: self.members(root) for root in roots if root in live}

    def chains(self, only_suspended: bool = False) -> list[dict]:
        """The chains going: root, mode, whether suspended, their tasks."""
        if self.scope is not None:
            raise TaskError("chains are listed by the user, not from a task run")
        held, live, syncs = self.suspended(), set(self.live_chains()), self.syncs()
        return [{"root": root, "mode": mode, "suspended": root in held, "sync": syncs.get(root),
                 "tasks": sorted(self.members(root)), "build": build}
                for root, mode, build in self.db.execute("SELECT root, mode, build FROM chains ORDER BY root").fetchall()
                if root in live and (root in held or not only_suspended)]

    def chain_build(self, tid: int) -> str | None:
        """The set the chain `tid` heads or belongs to runs on (its release's `api.set.path`); None outside a chain
        going. Several chains: the lowest root's (a task shared by chains runs once, on the first chain's set)."""
        roots = self.chain_roots(tid)
        if not roots:
            return None
        row = self.db.execute("SELECT build FROM chains WHERE root=?", (roots[0],)).fetchone()
        return row["build"] if row else None

    def rebuild(self, tid: int) -> tuple[int, str | None, str]:
        """The chain `tid` heads or belongs to runs on the set this command runs on from now on (its steps and its
        agents' next starts): the user's word for a chain released on a set that cannot carry it (a bug of echo's
        fixed since). Never by itself, never from a task run. Returns the root, the old build and the new one."""
        if self.scope is not None:
            raise TaskError("a chain is moved to another set on the user's word, not from a task run")
        root = self.chain_root(tid, "move to this set")
        new = str(self.api.set.path)
        with self.db:
            old = self.db.execute("SELECT build FROM chains WHERE root=?", (root,)).fetchone()["build"]
            self.db.execute("UPDATE chains SET build=? WHERE root=?", (new, root))
            self._log(root, "chain_build", old=old, new=new)
        return root, old, new

    def suspended_tasks(self) -> set[int]:
        """Tasks of a suspended chain: the runner leaves them alone."""
        return set().union(*self.suspended().values())

    def released(self, root: int, mode: str, suspended: bool = False) -> None:
        """`root` was released: it heads a chain from now on; a chain released before keeps its mode and its build.
        `suspended`: it starts out suspended, in the same transaction. The chain's build is the set it was released
        on (`api.set.path`): its steps keep it (`ECHO_BUILD`) until the chain is over, whatever the pin becomes."""
        with self.db:
            self._register(root, mode, suspended)

    def _register(self, root: int, mode: str, suspended: bool = False) -> None:
        """released's rows, inside the caller's transaction."""
        self.db.execute("INSERT OR IGNORE INTO chains VALUES (?,?,?,?)", (root, mode, now(), str(self.api.set.path)))
        if suspended:
            self._set_suspended(root, True)

    def joins(self, linked) -> int | None:
        """A new task or link touching `linked`: refused when one of them is in a static chain still going; else
        the root of a dynamic chain it joins, if any."""
        roots = self._joining(linked)
        return roots[0] if roots else None

    def _joining(self, linked) -> list[int]:
        roots = []
        for root, mode in self.db.execute("SELECT c.root, c.mode FROM chains c JOIN tasks t ON t.id = c.root "
                                          f"WHERE t.status NOT IN ({','.join('?' * len(FINISHED))}) ORDER BY c.root",
                                          FINISHED).fetchall():
            held = self.members(root)
            for tid in linked:
                if tid not in held:
                    continue
                if mode == "static":
                    raise TaskError(self._static(tid, root))
                if root not in roots:
                    roots.append(root)
        return roots

    def _static(self, tid: int, root: int) -> str:
        text = f"task {tid} is in chain {root}, released as static: its plan is fixed, it takes no new tasks or links."
        if self.scope is not None:
            return (text + f" Planning is not your job here. Finish task {self.scope}; work outside it goes to "
                    f"the backlog: `python _echo/client/echo.py tasks backlog \"title\" --body \"...\"`.")
        return text + f" To change the plan anyway: `python _echo/client/echo.py tasks chain {root} dynamic`."

    def _log(self, tid: int, event: str, **data) -> None:
        t = now()
        self.db.execute("INSERT INTO log (task, time, event, data) VALUES (?,?,?,?)",
                        (tid, t, event, json.dumps(data, ensure_ascii=False)))
        self.db.execute("UPDATE tasks SET updated=? WHERE id=?", (t, tid))

    # --- changes ---

    def key_record(self, key: str) -> tuple[int, str] | None:
        """(the task `add` made with the idempotency key KEY, the digest of what it was made as); None when there
        is none."""
        row = self.db.execute("SELECT k.task, k.digest FROM task_keys k JOIN tasks t ON t.id = k.task WHERE k.key=?",
                              (key,)).fetchone()
        return (int(row[0]), row[1]) if row else None

    def as_made(self, tid: int) -> NewTask:
        """Task TID as `add` would make it now (its title, type, origin, labels, areas, dependencies, fields and
        description): its digest is its add key's while nothing of it changed."""
        row = self._get(tid)
        col = lambda sql: [r[0] for r in self.db.execute(sql, (tid,))]  # noqa: E731
        desc = self.db.execute("SELECT text FROM sections WHERE task=? AND name='description'", (tid,)).fetchone()
        return NewTask(row["title"], row["type"], row["origin"], col("SELECT label FROM labels WHERE task=?"),
                       col("SELECT area FROM areas WHERE task=?"), col("SELECT on_task FROM deps WHERE task=?"),
                       {r[0]: json.loads(r[1]) for r in self.db.execute("SELECT key, value FROM fields WHERE task=?",
                                                                       (tid,))},
                       desc[0] if desc else None)

    def retried(self, key: str, new: NewTask) -> int | None:
        """The task made with KEY as NEW: its id (KeyTaken's answer); None when the key made none. A task made with
        it as anything else (another maker, payload or description), or one the caller cannot see, is a conflict:
        a key is never an answer for another task."""
        had = self.key_record(key)
        if had is None:
            return None
        tid, digest = had
        try:
            self._get(tid)
        except TaskError:
            raise TaskError(f"the add key {key} is a task you cannot see") from None
        if digest != new.digest():
            raise TaskError(f"the add key {key} is task {tid}, made as another task (maker, title, type, labels, "
                            "areas, dependencies, fields or description)")
        return tid

    def check_key(self, tid: int, key: str) -> None:
        """Refuses unless task TID is the one made with KEY and is still what it was made as."""
        check_add_key(key)
        had = self.key_record(key)
        if had is None or had[0] != tid:
            raise TaskError(f"task {tid} is not the one made with the add key {key}")
        if self.as_made(tid).digest() != had[1]:
            raise TaskError(f"task {tid} changed since it was made with the add key {key}")

    def add(self, title: str, type_: str = "task", labels=(), areas=(), deps=(), fields=None,
            backlog: bool = False, key: str | None = None, description: str | None = None) -> int:
        """A new draft; its id. DESCRIPTION: its description section, written with it. KEY: an idempotency key,
        recorded in the same transaction: a key `add` made the same task with already raises KeyTaken with that task
        (whoever made it first, however close in time); made as another task, or invisible to the caller, it is a
        TaskError."""
        self._live()
        if key is not None:
            check_add_key(key)
        labels = list(dict.fromkeys(labels))
        if not backlog and BACKLOG not in labels:
            fields = {**self.workflow.defaults.get(type_, {}), **(fields or {})}
        for k, v in (fields or {}).items():
            check_field(k, v)
        roots = []
        if backlog or BACKLOG in labels:  # a backlog item however it was asked for: no links, no chain is touched
            if deps:
                raise TaskError("a backlog item takes no dependencies: it is sorted into a chain later")
            labels += [BACKLOG] * (BACKLOG not in labels)
        else:
            for d in deps:
                self._get(d)
            roots = self._joining({*deps, *([self.scope] if self.scope is not None else [])})
        new = NewTask(title, type_, self.scope, labels, list(dict.fromkeys(areas)), list(dict.fromkeys(deps)),
                      json.loads(json.dumps(fields or {}, ensure_ascii=False)), description)
        if key is not None and (had := self.retried(key, new)) is not None:
            raise KeyTaken(had)
        try:
            with self.db:
                tid = self._insert(new, roots, key)
        except sqlite3.IntegrityError:
            if key is None or self.key_record(key) is None:
                raise
            had = self.retried(key, new)  # another process made it between the check and this transaction
            raise KeyTaken(had) from None
        return tid

    def _insert(self, new: NewTask, roots, key: str | None) -> int:
        """add's rows, inside its transaction; the key's row first among them, so a taken key writes nothing."""
        t = now()
        tid = self.db.execute("INSERT INTO tasks (type, title, status, created, updated, origin) "
                              "VALUES (?,?,?,?,?,?)", (new.type, new.title, START, t, t, new.origin)).lastrowid
        if key is not None:
            self.db.execute("INSERT INTO task_keys VALUES (?,?,?)", (key, tid, new.digest()))
        self.db.executemany("INSERT OR IGNORE INTO labels VALUES (?,?)", [(tid, x) for x in new.labels])
        self.db.executemany("INSERT OR IGNORE INTO areas VALUES (?,?)", [(tid, x) for x in new.areas])
        self.db.executemany("INSERT OR IGNORE INTO deps VALUES (?,?)", [(tid, d) for d in new.deps])
        self.db.executemany("INSERT OR IGNORE INTO joined VALUES (?,?)", [(tid, r) for r in roots])
        self.db.executemany("INSERT OR REPLACE INTO fields VALUES (?,?,?)",
                            [(tid, k, json.dumps(v, ensure_ascii=False)) for k, v in new.fields.items()])
        self._log(tid, "created", type=new.type, title=new.title, labels=list(new.labels), areas=list(new.areas),
                  deps=list(new.deps), fields=new.fields)
        if new.description is not None:
            self.db.execute("INSERT INTO sections VALUES (?,?,?,?,?)", (tid, "description", new.description, None, 1))
            self._log(tid, "section_set", name="description", opens_at=None, append=False)
        return tid

    def spawn(self, tid: int, title: str, type_: str = "task", labels=(), areas=(), fields=None) -> tuple[int, bool]:
        """A task made on the fly by `tid` (its own run, or a script with no scope, as a type's script): the new one
        depends on `tid` and takes its place, so what waited for `tid` waits for the new one; a chain `tid` heads is
        headed by the new one (its mode, suspension, sync, keys); a chain `tid` syncs is synced by the new one. Allowed
        in a static chain too: the plan does not grow, the step does. Returns the new id and whether it opens at once
        (`tid` is in a chain going, or is not a draft: a sync, any task the runner runs)."""
        task = self._writable(tid)
        if self.scope is not None and self.scope != tid:
            raise TaskError(f"task {tid}: only its own run spawns from it; you work on task {self.scope}")
        if task["status"] in FINISHED:
            raise TaskError(f"task {tid} is {task['status']}: a finished task spawns nothing")
        if self.is_backlog(tid):
            raise TaskError(f"task {tid} is a backlog item: it spawns nothing")
        fields = {**self.workflow.defaults.get(type_, {}), **(fields or {})}
        for k, v in fields.items():
            check_field(k, v)
        live = [r for r in self.live_chains() if tid in self.members(r)]
        t = now()
        with self.db:
            new = self.db.execute("INSERT INTO tasks (type, title, status, created, updated, origin) "
                                  "VALUES (?,?,?,?,?,?)", (type_, title, START, t, t, tid)).lastrowid
            self.db.executemany("INSERT OR IGNORE INTO labels VALUES (?,?)", [(new, x) for x in labels])
            self.db.executemany("INSERT OR IGNORE INTO areas VALUES (?,?)", [(new, x) for x in areas])
            self.db.executemany("INSERT OR REPLACE INTO fields VALUES (?,?,?)",
                                [(new, k, json.dumps(v, ensure_ascii=False)) for k, v in (fields or {}).items()])
            waiting = [r[0] for r in self.db.execute("SELECT task FROM deps WHERE on_task=?", (tid,))]
            self.db.execute("UPDATE deps SET on_task=? WHERE on_task=?", (new, tid))
            self.db.execute("INSERT INTO deps VALUES (?,?)", (new, tid))
            heads = self.db.execute("SELECT 1 FROM chains WHERE root=?", (tid,)).fetchone() is not None
            if heads:
                for table in ("chains", "suspended", "syncs", "chain_keys", "joined"):
                    self.db.execute(f"UPDATE {table} SET root=? WHERE root=?", (new, tid))
            self.db.execute("UPDATE syncs SET task=? WHERE task=?", (new, tid))  # a sync's: the chain waits for the new one
            self._log(new, "created", type=type_, title=title, labels=list(labels), areas=list(areas), deps=[tid],
                      fields=fields or {}, spawned_by=tid)
            self._log(tid, "spawned", task=new, took_over=waiting, chain=bool(heads))
        return new, bool(live) or task["status"] != START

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
            self._moved(tid, old, status, reason)
        return old

    def move_from(self, tid: int, old: str, status: str, reason: str = "") -> bool:
        """Moves TID from OLD to STATUS in one write transaction, only while it is still OLD; whether it moved (a
        caller that lost a race to another mover changes nothing)."""
        with self._writing():
            if self._writable(tid)["status"] != old:
                return False
            self.check_move(tid, status)
            self._moved(tid, old, status, reason)
        return True

    def _moved(self, tid: int, old: str, status: str, reason: str) -> None:
        """move's rows, inside the caller's transaction."""
        self.db.execute("UPDATE tasks SET status=? WHERE id=?", (status, tid))
        if old == CLOSED and status != CLOSED:  # reopened: the link to the chain goes
            self.db.execute("DELETE FROM fields WHERE task=? AND key=?", (tid, CLOSED_BY))
        self._log(tid, "moved", old=old, new=status, reason=reason)
        if status != old:  # a hand-in waits in work only: any move settles it
            self.db.execute("DELETE FROM handins WHERE task=?", (tid,))
        if status in FINISHED:  # a chain that is over is not suspended; a reopened root does not come back so
            self.db.execute("DELETE FROM suspended WHERE root=?", (tid,))
            self.db.execute("DELETE FROM syncs WHERE root=?", (tid,))
        if status == "dropped":  # a sync given up: its chain stays suspended, by hand from now on
            for (root,) in self.db.execute("SELECT root FROM syncs WHERE task=?", (tid,)).fetchall():
                self.db.execute("DELETE FROM syncs WHERE root=?", (root,))
                self._log(root, "chain_sync_dropped", task=tid)

    def claim(self, tid: int) -> bool:
        """Moves an open task to work unless someone else did first; True when this caller got it."""
        with self.db:
            got = self.db.execute("UPDATE tasks SET status='work' WHERE id=? AND status=? AND NOT EXISTS "
                                  "(SELECT 1 FROM labels WHERE task=? AND label=?)", (tid, POOL, tid, BACKLOG)).rowcount
            if got:
                self._log(tid, "moved", old=POOL, new="work", reason=excl.CLAIMED)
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

    def release_plan(self, root: int, key: str | None = None, suspended: bool = False, priority: int | None = None,
                     keys=()) -> list[int]:
        """The drafts `release ROOT` moves to open (ROOT and the drafts it depends on, dependencies first), after
        every check of the release: KEY (ROOT is the task made with it, unchanged), each draft's selection and move,
        a suspended release of a finished chain, the priority, the chain's keys. `release` checks it all again in its
        transaction; this is what the caller asks the before-move vetoes about."""
        if key is not None:
            self.check_key(root, key)
        ids = self.release_order(root)
        for tid in ids:
            try:
                selection(self.as_made(tid).fields)
            except TaskError as e:
                raise TaskError(f"task #{tid} cannot be released: {e}") from None
            self.check_move(tid, POOL)
        status = self._get(root)["status"]
        if suspended and status in FINISHED:
            raise TaskError(f"#{root} is {status}: its chain is finished, nothing to release or suspend")
        if priority is not None:
            check_field("priority", priority)
        if keys:
            self._check_chain_keys(keys)
        return ids

    def release(self, root: int, mode: str, ids: list[int], key: str | None = None, suspended: bool = False,
                priority: int | None = None, keys=()) -> list[int]:
        """Releases ROOT in one write transaction: the checks of `release_plan`, the priority of the chain's
        unfinished tasks, its keys, its chain (MODE, this set's build; SUSPENDED: held from the start) and the moves
        of IDS to open, all or none: a stop in between leaves the drafts as they were, never open without their
        chain. IDS are the drafts the before-move vetoes passed (`release_plan` before): drafts that are no longer
        those (another writer added a dependency, released or changed one since) release nothing. Notifying is the
        caller's, after this returns."""
        with self._writing():
            now_ids = self.release_plan(root, key, suspended, priority, keys)
            if now_ids != list(ids):
                raise TaskError(f"#{root}: its drafts changed while it was released (checked: "
                                f"{' '.join('#' + str(t) for t in ids) or 'none'}; now: "
                                f"{' '.join('#' + str(t) for t in now_ids) or 'none'}): release it again")
            if priority is not None:
                for tid in sorted(self.members(root) | set(ids)):
                    if self._get(tid)["status"] not in FINISHED:
                        self._writable(tid)
                        self._set_field(tid, "priority", priority, remove=priority == 0)
            if keys:
                self._chain_keys(root, keys)
            self._register(root, mode, suspended)
            for tid in ids:
                self._moved(tid, START, POOL, f"released with #{root}")
        return list(ids)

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
        roots = []
        if on:
            for t in (tid, on_task):
                if self.is_backlog(t):
                    raise TaskError(f"task {t} is a backlog item: it takes no dependencies")
            roots = self._joining({tid, on_task})
        self._set_member("deps", "on_task", "dep", tid, on_task, on)
        with self.db:  # a task linked to a dynamic chain's member is of that chain from now on; unlinked, it leaves
            self.db.executemany("INSERT OR IGNORE INTO joined VALUES (?,?)",
                                [(tid, r) for r in roots if tid not in self.members(r)])
            if not on:
                self._prune_joined()

    def _prune_joined(self) -> None:
        """A task joined a dynamic chain through a dependency on one of its members, or by being made in a member's
        run; it leaves the chain when neither holds any more (and what joined through it leaves with it)."""
        changed = True
        while changed:
            changed = False
            for tid, root in self.db.execute("SELECT task, root FROM joined").fetchall():
                others = self.members(root) - {tid}
                deps = {r[0] for r in self.db.execute("SELECT on_task FROM deps WHERE task=?", (tid,))}
                origin = self.db.execute("SELECT origin FROM tasks WHERE id=?", (tid,)).fetchone()
                if tid in {root} | self._ancestors(root) or not (deps & others or origin and origin[0] in others):
                    self.db.execute("DELETE FROM joined WHERE task=? AND root=?", (tid, root))
                    changed = True

    def _ancestors(self, tid: int) -> set[int]:
        """Everything `tid` depends on, however deep, in one recursive read."""
        rows = self.db.execute(
            "WITH RECURSIVE a(id) AS (SELECT ? UNION SELECT d.on_task FROM deps d JOIN a ON d.task = a.id) "
            "SELECT id FROM a", (tid,)).fetchall()
        return {r[0] for r in rows} - {tid}

    def field(self, tid: int, key: str, value=None, remove: bool = False) -> None:
        self._writable(tid)
        if not remove:
            check_field(key, value)
        with self.db:
            self._set_field(tid, key, value, remove)

    def _set_field(self, tid: int, key: str, value, remove: bool) -> None:
        if remove:
            self.db.execute("DELETE FROM fields WHERE task=? AND key=?", (tid, key))
        else:
            self.db.execute("INSERT OR REPLACE INTO fields VALUES (?,?,?)",
                            (tid, key, json.dumps(value, ensure_ascii=False)))
        self._log(tid, "field_removed" if remove else "field_set", key=key, value=None if remove else value)

    def set_priority(self, tids: list[int], value: int) -> None:
        """The same priority on every task of `tids`, all or none; 0 removes the field (the default)."""
        check_field("priority", value)
        for tid in tids:
            self._writable(tid)
        with self.db:
            for tid in tids:
                self._set_field(tid, "priority", value, remove=value == 0)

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
        """Statuses the task has been in, now or before; a hand-in counts as done (a section opening at done opens
        for the round its finish sends back)."""
        out = {START, self._get(tid)["status"]}
        for event, data in self.db.execute("SELECT event, data FROM log WHERE task=? AND event IN ('moved', "
                                           "'handed_in')", (tid,)):
            out.add(json.loads(data)["new"] if event == "moved" else "done")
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

    def active(self) -> list[int]:
        """The tasks a person's view may show as units outside a chain: open, repeat, work or blocked, not a backlog
        item. One SQL read, never `ids()`: history is not walked for a picture that has nothing in it."""
        vis = self.readable()
        rows = self.db.execute(
            "SELECT t.id FROM tasks t WHERE t.status IN (?,?,?,?) AND NOT EXISTS "
            "(SELECT 1 FROM labels l WHERE l.task=t.id AND l.label=?) ORDER BY t.id",
            (POOL, *CANDIDATE_STATUSES, BACKLOG)).fetchall()
        return [r[0] for r in rows if vis is None or r[0] in vis]

    def briefs(self, tids) -> list[dict]:
        """The status view's projection for many tasks in a handful of reads: a chain is walked, not each task with
        its own four queries. Slices stay inside the connection's variable limit (a huge dynamic chain)."""
        tids = list(tids)
        if not tids:
            return []
        try:
            size = max(1, self.db.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER) - 8)
        except (AttributeError, sqlite3.Error):
            size = 900
        if len(tids) > size:  # SQLite's parameter limit: read it in slices, in id order
            return [row for i in range(0, len(tids), size) for row in self.briefs(tids[i:i + size])]
        vis = self.readable()
        marks = ",".join("?" * len(tids))
        rows = [r for r in self.db.execute(f"SELECT * FROM tasks WHERE id IN ({marks}) ORDER BY id", tids)
                if vis is None or r["id"] in vis]
        ids = [r["id"] for r in rows]
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        fields: dict[int, dict] = {}
        for r in self.db.execute(f"SELECT task, key, value FROM fields WHERE task IN ({marks}) ORDER BY task, key",
                                 ids):
            fields.setdefault(r["task"], {})[r["key"]] = json.loads(r["value"])
        deps: dict[int, list[int]] = {}
        for r in self.db.execute(f"SELECT task, on_task FROM deps WHERE task IN ({marks}) ORDER BY task, on_task",
                                 ids):
            deps.setdefault(r["task"], []).append(r["on_task"])
        backlog = {r[0] for r in self.db.execute(
            f"SELECT task FROM labels WHERE label=? AND task IN ({marks})", (BACKLOG, *ids))}
        return [self._base(row, fields.get(row["id"], {}), deps.get(row["id"], []), row["id"] in backlog)
                for row in rows]

    @staticmethod
    def _base(row, fields: dict, deps: list[int], backlog: bool) -> dict:
        """The projection `brief`/`briefs` and `get` share: what is one task, without the parts only one reader
        needs."""
        return {"id": row["id"], "type": row["type"], "title": row["title"], "status": row["status"],
                "fields": fields, "deps": deps, "backlog": backlog}

    def get(self, tid: int, all_sections: bool = False, suspended: dict[int, set[int]] | None = None,
            exclusion: excl.Exclusion | bool = False) -> dict:
        """`suspended`: what `suspended()` answers, when the caller reads many tasks and has it already.
        `exclusion`: True (or what `exclusion()` answers, read once for many tasks) adds `exclusive`: its keys, those
        it holds now, why it waits for one; left out otherwise (the runner reads tasks often and needs none)."""
        row = self._get(tid)
        suspended = self.suspended() if suspended is None else suspended
        exclusion = self.exclusion() if exclusion is True else exclusion
        all_sections = all_sections and self.scope is None  # a task run sees a section once it opens
        q = lambda sql: [r[0] for r in self.db.execute(sql, (tid,))]  # noqa: E731
        reached = self.reached(tid)
        sections = [{"name": r["name"], "text": r["text"], "opens_at": r["opens_at"]} for r in
                    self.db.execute("SELECT * FROM sections WHERE task=? ORDER BY pos", (tid,))
                    if all_sections or r["opens_at"] is None or r["opens_at"] in reached]
        vis = self.readable()
        held = [root for root, members in suspended.items() if tid in members]
        syncs = self.syncs() if held else {}
        fields = {r["key"]: json.loads(r["value"]) for r in
                  self.db.execute("SELECT key, value FROM fields WHERE task=? ORDER BY key", (tid,))}
        out = {
            **self._base(row, fields, q("SELECT on_task FROM deps WHERE task=? ORDER BY on_task"), self.is_backlog(tid)),
            "priority": priority_of(fields),
            "created": row["created"], "updated": row["updated"], "origin": row["origin"],
            "labels": q("SELECT label FROM labels WHERE task=? ORDER BY label"),
            "areas": q("SELECT area FROM areas WHERE task=? ORDER BY area"),
            "suspended": held,
            "handed_in": self.handed_in(tid),
            "sync": {str(root): syncs[root] for root in held if root in syncs},  # suspended for these sync tasks
            "waits_for_suspended": self._waits_for(tid, suspended),
            "dependents": [d for d in q("SELECT task FROM deps WHERE on_task=? ORDER BY task")
                           if vis is None or d in vis],
            "sections": sections,
            "findings": [dict(r) for r in self.db.execute("SELECT id, text, time FROM findings WHERE task=? ORDER BY id",
                                                          (tid,))],
            "times": self.times(tid),
        }
        if exclusion:
            out["exclusive"] = exclusion.of(tid)  # its keys, those it holds now, why it waits for one
        return out

    def _waits_for(self, tid: int, suspended: dict[int, set[int]]) -> list[int]:
        """Roots of the suspended chains that hold a dependency of `tid` which is not done."""
        if not suspended:
            return []
        deps = {r[0] for r in self.db.execute(
            "SELECT d.on_task FROM deps d JOIN tasks t ON t.id = d.on_task WHERE d.task=? AND t.status != 'done'", (tid,))}
        return sorted(root for root, held in suspended.items() if deps & held)

    def ids(self, backlog: bool = False) -> list[int]:
        """The ids `list` goes through: what the run may list, and with `backlog` every backlog item as well."""
        vis = self.readable() if backlog else self.listed()
        return [r[0] for r in self.db.execute("SELECT id FROM tasks ORDER BY id") if vis is None or r[0] in vis]

    def ready(self, tid: int) -> bool:
        """Open, and everything it depends on is done."""
        if self._get(tid)["status"] != POOL or self.is_backlog(tid):
            return False
        return all(r[0] == "done" for r in self.db.execute(
            "SELECT t.status FROM deps d JOIN tasks t ON t.id = d.on_task WHERE d.task=?", (tid,)))

    def find(self, statuses=(), labels=(), types=(), areas=(), text: str = "", ready: bool = False,
             depends_on: int | None = None, exclusion: bool = False, backlog: bool = False) -> list[dict]:
        """`exclusion`: each task gets `exclusive` (see `get`). `backlog`: also the backlog items the run does not
        work with (`list --backlog`)."""
        out = []
        suspended, exclusion = self.suspended(), self.exclusion() if exclusion else False
        where, args = [], []
        if statuses:
            statuses = list(statuses)
            where.append(f"status IN ({','.join('?' * len(statuses))})")
            args += statuses
        if types:
            types = list(types)
            where.append(f"type IN ({','.join('?' * len(types))})")
            args += types
        if ready:  # the cheap checks before get(): open, not backlog, every dependency done
            where += ["status = ?", "id NOT IN (SELECT task FROM labels WHERE label = ?)",
                      "NOT EXISTS (SELECT 1 FROM deps d JOIN tasks dt ON dt.id = d.on_task "
                      "WHERE d.task = tasks.id AND dt.status != 'done')"]
            args += [POOL, BACKLOG]
        query = "SELECT id FROM tasks" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id"
        vis = self.readable() if backlog else self.listed()
        for (tid,) in self.db.execute(query, args):
            if vis is not None and tid not in vis:
                continue
            t = self.get(tid, all_sections=True, suspended=suspended, exclusion=exclusion)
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
        suspended = self.suspended()
        for tid in self.ids():
            t = self.get(tid, all_sections=True, suspended=suspended)
            t.pop("times")
            t.pop("dependents")
            t.pop("suspended")
            t.pop("sync")
            t.pop("waits_for_suspended")
            t.pop("handed_in")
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
                selection(r.get("fields", {}), required=False)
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
