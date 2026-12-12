"""Exclusion keys: tasks and chains that never run at the same time (docs/design/exclusion.md).

A key is a string. A holder declares keys: a task (its type's keys from tasks.d `"exclusive": {"TYPE": [...]}` plus
its field `exclusive`) or a chain (`chain ID exclusive KEY...`, `release ID --exclusive KEY`). A task holds its keys
from its first start until it is done or dropped (rounds, repeats, retries and its finish included; blocked keeps
holding); a chain from the first start of one of its tasks until its root is done or dropped. Handoff: a task that
depends on a task with the same key (directly or along any dependency path, tasks without the key in between too)
holds the key while that one holds it and takes it over when that one is done, with no gap: it holds it from then on,
started or not, so N tasks in a row with a key hold it from the first's start to the last's done. Only a task that
was already out of draft when the other was done takes it over, and only while every task it depends on can still be
done (none dropped or closed): a dropped holder hands nothing over. Two holders conflict on a key unless one holds the other's tasks (a task of a chain with the
same key is inside it) or one task depends on the other (they never run together anyway). Of two conflicting
holders that both hold, the one that began first keeps the key (the same moment: the lower id); a candidate (a task
the runner could start, repeat or continue) waits while a conflicting holder holds a key it needs, and of the
candidates waiting for a free key the highest priority, then the lowest id, goes first. Everything here is read from
the store (statuses, the log, the runner's runs), so a restarted runner sees the same.
"""
import json
import sqlite3
from dataclasses import dataclass, field

ENDS = ("done", "dropped", "draft", "closed")  # a task here holds nothing (but while its finish runs)
CLAIMED = "taken by the runner"  # the reason of the runner's claim: a move to work that is not a start yet
CANDIDATES = ("open", "repeat", "work")  # statuses of a task the runner may start, repeat or continue


@dataclass
class Span:
    """A task's hold: when it first started, when its current span began (None: it holds nothing now), when its last
    span ended."""
    first: tuple | None = None
    since: tuple | None = None
    running: bool = False  # a session or a finish of it runs
    end: tuple | None = None
    alive: tuple | None = None  # since when it is out of draft (dropped, closed): it can take a key over from then on


@dataclass
class Holder:
    kind: str  # task (one per task and key: one key can be handed over to it, another not) | chain
    id: int  # the task, the chain's root
    keys: set
    members: set
    since: tuple | None = None  # (time, seq) its hold began; None: it holds nothing now
    after: set = field(default_factory=set)  # a task's: every task it depends on, directly or not
    handed: int | None = None  # a task's: the task it took the key over from (it holds the key, started or not)
    started: bool = True  # False: a task holding a key only because it was handed over, not started since

    def name(self) -> str:
        return f"#{self.id}" if self.kind == "task" else f"chain #{self.id}"

    def nested(self, other: "Holder") -> bool:
        """Never against each other: one holds the other's tasks, or one task depends on the other."""
        return self.members <= other.members or other.members <= self.members \
            or self.id in other.after or other.id in self.after

    def ahead(self, other: "Holder") -> bool:
        """This one holds and began holding before `other` (the same moment: the lower id). A holder that started
        comes before one only handed the key (one started by hand in the gap, against the order: it is not taken
        back)."""
        if self.since is None:
            return False
        if other.since is None or self.started != other.started:
            return other.since is None or self.started
        return (self.since, self.id) < (other.since, other.id)

    def info(self) -> dict:
        return {"kind": self.kind, "id": self.id, "name": self.name(), "keys": sorted(self.keys),
                "tasks": sorted(self.members), "since": self.since[0] if self.since else None,
                "handed": self.handed}


@dataclass
class Exclusion:
    holders: list = field(default_factory=list)
    status: dict = field(default_factory=dict)  # task -> status
    rank: dict = field(default_factory=dict)  # candidate task -> (-priority, id): lower goes first
    ready: set = field(default_factory=set)  # candidates that could be taken now (open and ready, or repeat)

    def claims(self, tid: int) -> list:
        return [h for h in self.holders if tid in h.members]

    def keys(self, tid: int) -> list[str]:
        return sorted(set().union(*(h.keys for h in self.claims(tid))))

    def holding(self, h: Holder, tid: int) -> bool:
        """`h` (a claim of `tid`) holds its keys now: its hold is going and no other holder is ahead of it (two tasks
        handed one key, a fork: the other one holds it)."""
        return h.since is not None and self.behind(h, tid) is None

    def holds(self, tid: int) -> list[str]:
        """The keys `tid` holds now, through itself (its own or handed over) or its chain."""
        return sorted(set().union(*(h.keys for h in self.claims(tid) if self.holding(h, tid))))

    def behind(self, h: Holder, tid: int) -> tuple[str, Holder] | None:
        """A key of `h` (a claim of `tid`) and the conflicting holder that has it first, if any."""
        for other in self.holders:
            if other is h or other.since is None or tid in other.members or h.nested(other):
                continue
            common = h.keys & other.keys
            if common and other.ahead(h):
                return min(common), other
        return None

    def held_by(self, tid: int) -> tuple[str, Holder] | None:
        """A key `tid` needs and the holder that has it first, if any."""
        for h in self.claims(tid):
            found = self.behind(h, tid)
            if found:
                return found
        return None

    def first(self, tid: int, skip=()) -> tuple[str, int] | None:
        """A free key `tid` needs and a waiting candidate ahead of it (higher priority, then lower id) that needs it
        too and could go now."""
        mine = self.rank.get(tid)
        if mine is None:
            return None
        for h in self.claims(tid):
            if h.since is not None:
                continue  # its hold is going: no waiting candidate comes before it
            for y in sorted(self.ready - {tid} - set(skip), key=lambda t: self.rank[t]):
                if self.rank[y] >= mine:
                    break
                if y in h.members:
                    continue
                for hy in self.claims(y):
                    common = h.keys & hy.keys
                    if common and hy.since is None and tid not in hy.members and not h.nested(hy) \
                            and self.held_by(y) is None:
                        return min(common), y
        return None

    def waits(self, tid: int, skip=()) -> dict | None:
        """Why the candidate `tid` may not go now: {key, by, text}; None when nothing holds it back. `skip`: more
        tasks that cannot go now whatever the keys (the runner's busy ones): they come before nobody, like those with
        a session running or a dependency whose session or finish still runs, left out of `ready` already."""
        if self.status.get(tid) not in CANDIDATES:
            return None
        held = self.held_by(tid)
        if held:
            key, h = held
            return {"key": key, "by": h.info(), "text": f"waits for {key} held by {h.name()}"}
        ahead = self.first(tid, skip)
        if ahead:
            key, y = ahead
            return {"key": key, "by": {"kind": "task", "id": y, "name": f"#{y}"},
                    "text": f"waits for {key}: #{y} goes first (higher priority or lower id)"}
        return None

    def of(self, tid: int, skip=()) -> dict:
        """What `show` and `list` print about the task: its keys, the keys it holds (and from whom it took one over),
        why it waits."""
        handed = {k: h.handed for h in self.claims(tid) if h.handed and self.holding(h, tid) for k in h.keys}
        return {"keys": self.keys(tid), "holds": self.holds(tid), "handed": handed, "waits": self.waits(tid, skip)}

    def table(self) -> list[dict]:
        """Every key declared: who holds it now, who waits for it."""
        keys = sorted(set().union(*(h.keys for h in self.holders))) if self.holders else []
        waits = {t: self.waits(t) for t in self.status if self.status[t] in CANDIDATES and self.claims(t)}
        out = []
        for k in keys:
            holding = sorted((h for h in self.holders if k in h.keys and self.holding(h, h.id)), key=lambda h: h.since)
            out.append({"key": k, "held_by": [h.info() for h in holding],
                        "waiting": sorted(t for t, w in waits.items() if w and w["key"] == k)})
        return out


def spans(db, tids, statuses: dict, created: dict, has_runs: bool) -> dict[int, Span]:
    """The hold of each task: replayed from its log (the runner's `started`, moves) and the runner's runs."""
    out = {}
    for tid in tids:
        events = [(r["time"], r["id"], r["event"], r["data"]) for r in db.execute(
            "SELECT id, time, event, data FROM log WHERE task=? AND event IN ('moved','started') ORDER BY id", (tid,))]
        running = False
        if has_runs:
            launches = [(e[0], e[1]) for e in events if e[2] == "moved" and _moved(e[3]).get("new") in ("work", "repeat")]
            for r in db.execute("SELECT started, ended, finish FROM runs WHERE task=?", (tid,)):
                # a run of the same second comes right after the move that launched it (the runner's claim or its
                # repeat), not before the moves of that second
                seq = min((i + 0.5 for t, i in launches if t == r["started"]), default=0)
                events.append((r["started"], seq, "run", "{}"))
                running = running or r["ended"] is None or r["finish"] == "running"
        span, last, moved_once = Span(), None, False
        for time, seq, event, data in sorted(events, key=lambda e: (e[0], e[1])):
            moved = _moved(data) if event == "moved" else {}
            if event == "moved":
                if not moved_once and moved.get("old") not in ENDS:
                    span.alive = (created.get(tid, ""), 0)  # made out of draft (an import)
                moved_once = True
                if moved.get("new") in ENDS:
                    span.alive = None
                elif span.alive is None:
                    span.alive = (time, seq)
            start = event in ("started", "run") or moved.get("new") in ("work", "repeat") \
                and moved.get("reason") != CLAIMED
            if start and span.since is None:
                span.since = last = (time, seq)
                span.first = span.first or span.since
            elif moved.get("new") in ENDS and span.since is not None:
                span.since, span.end = None, (time, seq)
        if not moved_once and statuses.get(tid) not in ENDS:
            span.alive = (created.get(tid, ""), 0)
        if statuses.get(tid) in ENDS and span.since is not None:
            span.since, span.end = None, span.end or span.since
        if running and span.since is None and span.first is not None:
            span.since = last  # done, but its session or its finish still runs: the span goes on
        span.running = running
        out[tid] = span
    return out


def _moved(data: str) -> dict:
    try:
        return json.loads(data)
    except ValueError:
        return {}


def build(store) -> Exclusion:
    """The holders and candidates of the store as they are now; empty at once when no task or chain going declares a
    key. Only tasks going (or with a session or finish running), the keyed tasks they depend on and the tasks of
    chains going are replayed: finished history costs nothing."""
    db, wf = store.db, store.workflow.exclusive
    fields = {r[0]: r[1] for r in db.execute("SELECT task, value FROM fields WHERE key='exclusive'")}
    chain_keys: dict[int, set] = {}
    try:
        for root, key in db.execute("SELECT root, key FROM chain_keys"):
            chain_keys.setdefault(root, set()).add(key)
    except sqlite3.OperationalError as e:
        if not (getattr(store, "readonly", False) and store.absent(e, "chain_keys")):
            raise  # a failed read of a table that exists: scheduling must not guess over it
        chain_keys = {}  # a read-only view of a database from before chain keys existed: nothing declares one
    if not (wf or fields or chain_keys):
        return Exclusion()
    status, types, created = {}, {}, {}
    for tid, st, type_, made in db.execute("SELECT id, status, type, created FROM tasks"):
        status[tid], types[tid], created[tid] = st, type_, made
    has_runs = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone() is not None
    busy = {r[0] for r in db.execute("SELECT DISTINCT task FROM runs WHERE ended IS NULL OR finish='running'")} \
        if has_runs else set()  # a session or a finish of it runs
    going = lambda t: status.get(t) not in ENDS or t in busy  # noqa: E731
    own: dict[int, set] = {}
    for tid, type_ in types.items():
        keys = set(wf.get(type_, [])) | set(keys_of(json.loads(fields[tid])) if tid in fields else [])
        if keys:
            own[tid] = keys
    released = {r[0] for r in db.execute("SELECT root FROM chains")}  # a root's keys wait for its release
    chains = {}
    for root in chain_keys:
        if root in status and root in released and (status[root] not in ENDS or busy):
            tids = store.members(root)
            if status[root] not in ENDS or tids & busy:
                chains[root] = tids
    keyed = sorted(t for t in own if going(t))
    if not (keyed or chains):
        return Exclusion()
    deps: dict[int, set] = {}
    for tid, on in db.execute("SELECT task, on_task FROM deps"):
        deps.setdefault(tid, set()).add(on)

    def ancestors(tid: int) -> set:
        seen, todo = set(), list(deps.get(tid, ()))
        while todo:
            t = todo.pop()
            if t not in seen:
                seen.add(t)
                todo.extend(deps.get(t, ()))
        return seen

    after = {tid: ancestors(tid) for tid in keyed}
    givers = {p for tid in keyed for p in after[tid] if own.get(p, set()) & own[tid]}
    span = spans(db, sorted((set(keyed) | givers | set().union(*chains.values())) & set(status)), status, created,
                 has_runs)
    started = lambda tids: [span[t].first for t in tids if t in span and span[t].first]  # noqa: E731
    gone = {t for t, st in status.items() if st in ("dropped", "closed")}  # never done: what depends on it never goes
    ex = Exclusion(status=status)
    for tid in keyed:
        mine, viable = span[tid], not after[tid] & gone
        for key in sorted(own[tid]):  # handoff: a task it depends on with the key holds it now, or was done
            given = []
            for p in after[tid] if viable else ():
                if key not in own.get(p, ()) or p not in span:
                    continue
                if span[p].since is not None:
                    given.append((span[p].since, p))  # holds it now: going, or its session or finish runs
                elif status[p] == "done" and span[p].end and mine.alive and mine.alive <= span[p].end:
                    given.append((span[p].end, p))  # done after this one came out of draft: handed over then
            since, handed = mine.since, None
            if given and (since is None or min(given)[0] < since):
                since, handed = min(given)
            ex.holders.append(Holder("task", tid, {key}, {tid}, since=since, after=after[tid], handed=handed,
                                     started=mine.since is not None or since is None))
    for root, tids in sorted(chains.items()):  # going until its root is done or dropped and nothing of it runs
        first = started(tids)
        ex.holders.append(Holder("chain", root, chain_keys[root], tids, since=min(first) if first else None))
    held = store.suspended_tasks()
    claimed = set().union(*(h.members for h in ex.holders)) if ex.holders else set()
    prio = {r[0]: r[1] for r in db.execute("SELECT task, value FROM fields WHERE key='priority'")}
    from .store import priority_of  # here: store imports this module
    for tid in sorted(claimed):  # could go now: not suspended, nothing of it or of its dependencies running
        if status.get(tid) in ("open", "repeat") and tid not in held and not store.is_backlog(tid) \
                and tid not in busy and not deps.get(tid, set()) & busy \
                and (status[tid] == "repeat" or all(status.get(d) == "done" for d in deps.get(tid, ()))):
            ex.ready.add(tid)
            ex.rank[tid] = (-priority_of({"priority": json.loads(prio[tid])} if tid in prio else {}), tid)
    return ex


def keys_of(value) -> list[str]:
    """The keys of a field `exclusive`: one key or a list of keys; anything else gives none (an old or imported
    value; writes are checked)."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [k for k in value if key_problem(k) is None]


def key_problem(key) -> str | None:
    """Why `key` is no exclusion key: a non-empty string of at most 100 characters, no spaces or commas."""
    if isinstance(key, str) and key and len(key) <= 100 and not any(c.isspace() or c == "," for c in key):
        return None
    return f"an exclusion key is a non-empty string of at most 100 characters, no spaces or commas: got {json.dumps(key, ensure_ascii=False)}"


def keys_problem(value) -> str | None:
    """Why `value` is no field `exclusive` (a key or a list of keys)."""
    for k in [value] if isinstance(value, str) else value if isinstance(value, list) else [None]:
        problem = key_problem(k)
        if problem:
            return f"exclusive: {problem}"
    return None
