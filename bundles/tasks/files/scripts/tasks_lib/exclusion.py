"""Exclusion keys: tasks and chains that never run at the same time (docs/design/exclusion.md).

A key is a string. A holder declares keys: a task (its type's keys from tasks.d `"exclusive": {"TYPE": [...]}` plus
its field `exclusive`), a chain (`chain ID exclusive KEY...`, `release ID --exclusive KEY`) or a segment of a chain
(`chain ID exclusive KEY... --tasks T...`). A task holds its keys from its first start until it is done or dropped
(rounds, repeats, retries and its finish included; blocked keeps holding); a chain or a segment from the first start
of one of its tasks until its last task is done or dropped (a chain: its root). Two holders conflict on a key unless
one holds the other's tasks (a task of a chain with the same key is inside it). Of two conflicting holders that both
hold, the one that started first keeps the key; a candidate (a task the runner could start, repeat or continue)
waits while a conflicting holder holds a key it needs, and of the candidates waiting for a free key the highest
priority, then the lowest id, goes first. Everything here is read from the store (statuses, the log, the runner's
runs), so a restarted runner sees the same.
"""
import json
from dataclasses import dataclass, field

ENDS = ("done", "dropped", "draft", "closed")  # a task here holds nothing (but while its finish runs)
CLAIMED = "taken by the runner"  # the reason of the runner's claim: a move to work that is not a start yet
CANDIDATES = ("open", "repeat", "work")  # statuses of a task the runner may start, repeat or continue


@dataclass
class Span:
    """A task's hold: when it first started, when its current span began (None: it holds nothing now)."""
    first: tuple | None = None
    since: tuple | None = None
    running: bool = False  # a session or a finish of it runs


@dataclass
class Holder:
    kind: str  # task | chain | segment
    id: int  # the task, the chain's root, the segment
    keys: set
    members: set
    root: int | None = None  # a segment's chain
    since: tuple | None = None  # (time, seq) its hold began; None: it holds nothing now

    def name(self) -> str:
        if self.kind == "task":
            return f"#{self.id}"
        if self.kind == "chain":
            return f"chain #{self.id}"
        return f"segment {' '.join('#' + str(t) for t in sorted(self.members))} of chain #{self.root}"

    def nested(self, other: "Holder") -> bool:
        return self.members <= other.members or other.members <= self.members

    def info(self) -> dict:
        return {"kind": self.kind, "id": self.id, "name": self.name(), "keys": sorted(self.keys),
                "tasks": sorted(self.members), "root": self.root, "since": self.since[0] if self.since else None}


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

    def holds(self, tid: int) -> list[str]:
        """The keys `tid` holds now, through itself, its chain or its segment."""
        return sorted(set().union(*(h.keys for h in self.claims(tid) if h.since is not None)))

    def held_by(self, tid: int) -> tuple[str, Holder] | None:
        """A key `tid` needs and the holder that has it first, if any."""
        for h in self.claims(tid):
            for other in self.holders:
                if other is h or other.since is None or tid in other.members or h.nested(other):
                    continue
                common = h.keys & other.keys
                if common and (h.since is None or other.since < h.since):
                    return min(common), other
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
        """Why the candidate `tid` may not go now: {key, by, text}; None when nothing holds it back. `skip`: tasks
        that cannot go now whatever the keys (the runner's busy ones): they come before nobody."""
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
        """What `show` and `list` print about the task: its keys, the keys it holds, why it waits."""
        return {"keys": self.keys(tid), "holds": self.holds(tid), "waits": self.waits(tid, skip)}

    def table(self) -> list[dict]:
        """Every key declared: who holds it now, who waits for it."""
        keys = sorted(set().union(*(h.keys for h in self.holders))) if self.holders else []
        waits = {t: self.waits(t) for t in self.status if self.status[t] in CANDIDATES and self.claims(t)}
        out = []
        for k in keys:
            holding = sorted((h for h in self.holders if k in h.keys and h.since is not None), key=lambda h: h.since)
            out.append({"key": k, "held_by": [h.info() for h in holding],
                        "waiting": sorted(t for t, w in waits.items() if w and w["key"] == k)})
        return out


def spans(db, tids, statuses: dict) -> dict[int, Span]:
    """The hold of each task: replayed from its log (the runner's `started`, moves) and the runner's runs."""
    has_runs = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone() is not None
    out = {}
    for tid in tids:
        events = [(r["time"], r["id"], r["event"], r["data"]) for r in db.execute(
            "SELECT id, time, event, data FROM log WHERE task=? AND event IN ('moved','started') ORDER BY id", (tid,))]
        running = False
        if has_runs:
            for r in db.execute("SELECT started, ended, finish FROM runs WHERE task=?", (tid,)):
                events.append((r["started"], 0, "run", "{}"))
                running = running or r["ended"] is None or r["finish"] == "running"
        span, last = Span(), None
        for time, seq, event, data in sorted(events, key=lambda e: (e[0], e[1])):
            moved = _moved(data) if event == "moved" else {}
            start = event in ("started", "run") or moved.get("new") in ("work", "repeat") \
                and moved.get("reason") != CLAIMED
            if start and span.since is None:
                span.since = last = (time, seq)
                span.first = span.first or span.since
            elif moved.get("new") in ENDS:
                span.since = None
        if statuses.get(tid) in ENDS:
            span.since = None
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
    """The holders and candidates of the store as they are now; empty at once when no key is declared anywhere."""
    db, wf = store.db, store.workflow.exclusive
    fields = {r[0]: r[1] for r in db.execute("SELECT task, value FROM fields WHERE key='exclusive'")}
    chain_keys: dict[int, set] = {}
    for root, key in db.execute("SELECT root, key FROM chain_keys"):
        chain_keys.setdefault(root, set()).add(key)
    segments = {}
    for sid, root, keys in db.execute("SELECT id, root, keys FROM segments"):
        segments[sid] = (root, set(json.loads(keys)), {r[0] for r in db.execute(
            "SELECT task FROM segment_tasks WHERE segment=?", (sid,))})
    if not (wf or fields or chain_keys or segments):
        return Exclusion()
    status = {r[0]: r[1] for r in db.execute("SELECT id, status FROM tasks")}
    types = {r[0]: r[1] for r in db.execute("SELECT id, type FROM tasks")}
    own: dict[int, set] = {}
    for tid, type_ in types.items():
        keys = set(wf.get(type_, [])) | set(keys_of(json.loads(fields[tid])) if tid in fields else [])
        if keys:
            own[tid] = keys
    released = {r[0] for r in db.execute("SELECT root FROM chains")}  # a root's keys wait for its release
    chains = {root: store.members(root) for root in chain_keys if root in status and root in released}
    members = set(own) | set().union(*chains.values(), *(s[2] for s in segments.values()))
    span = spans(db, sorted(members & set(status)), status)
    started = lambda tids: [span[t].first for t in tids if t in span and span[t].first]  # noqa: E731
    running = lambda tids: any(t in span and span[t].running for t in tids)  # noqa: E731
    ex = Exclusion(status=status)
    for tid, keys in sorted(own.items()):
        if status[tid] not in ENDS or running([tid]):
            ex.holders.append(Holder("task", tid, keys, {tid}, since=span[tid].since))
    for root, tids in sorted(chains.items()):  # going until its root is done or dropped and nothing of it runs
        if status[root] not in ENDS or running(tids):
            first = started(tids)
            ex.holders.append(Holder("chain", root, chain_keys[root], tids, since=min(first) if first else None))
    for sid, (root, keys, tids) in sorted(segments.items()):  # going until its last task is done or dropped
        if any(status.get(t) not in ENDS for t in tids) or running(tids):
            first = started(tids)
            ex.holders.append(Holder("segment", sid, keys, tids, root=root, since=min(first) if first else None))
    held = store.suspended_tasks()
    claimed = set().union(*(h.members for h in ex.holders)) if ex.holders else set()
    prio = {r[0]: r[1] for r in db.execute("SELECT task, value FROM fields WHERE key='priority'")}
    from .store import priority_of  # here: store imports this module
    for tid in sorted(claimed):
        if status.get(tid) in ("open", "repeat") and tid not in held and not store.is_backlog(tid) \
                and (status[tid] == "repeat" or all(status.get(d) == "done" for (d,) in db.execute(
                    "SELECT on_task FROM deps WHERE task=?", (tid,)))):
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
