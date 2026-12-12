"""The tasks bundle's `echo:status` report (docs/design/status.md): every unit in work as one card.

A unit is a chain in flight (the released root and everything it depends on) or a task outside any chain: both the
same card. The card says its name and title, done/total, the step now, what runs, what waits and why, and its PR
link. A chain still going through the merge into dev (merge-dev, post-merge-tests, land) is reported under stage
`dev`; a finished chain is not reported. A release is a workflow's own card (matt-flow reports it under `staging`);
tasks alone still gives it one there.

The task store gives the units, their statuses, deps, suspension, exclusion keys and PR fields; what runs and why a
step waits come from the runner's tables in the same database through `runner_lib.live` (bundle runner, when it is
installed). Read only: the reporter's store is opened without a write (see `Store(readonly=True)`), so a status run
writes nothing; a database from before a table existed reads that table as empty.

The workflow-specific part is the three tables at the top: a task type's plain step word, its stage, and the bundle
that gives a type its card instead of this one. They are kept together so a workflow's rename or new phase is changed
with it, never scattered through the view.
"""
import json
import sqlite3

from .store import FINISHED, POOL, Store

# --- the workflow's task types as this generic view reads them: one place --------------------------------------
STEP_WORDS = {
    "task": "work",
    "work": "work",
    "tests": "tests",
    "tests-slow": "tests",
    "owner-check": "owner check",
    "chain-end": "hand-in",
    "merge-dev": "merge",
    "post-merge-tests": "tests",
    "land": "merge",
    "release": "release",
    "sync": "sync",
}
STAGE_WORDS = {  # the merge into dev, all its phases, and the release: not block 1
    "merge-dev": "dev",
    "post-merge-tests": "dev",
    "land": "dev",
    "release": "staging",
}
CARD_OWNERS = {"release": "matt-flow"}  # that bundle's own echo:status report gives this type its card
WORK_FIELD = "work"  # a check or tests task names the work it is about: its PR is the unit's while it is the step
RUNNING = ("work", "repeat")  # a step started and not ended (its session or its finish may be between runs)
WAITING = (POOL, "repeat")  # the runner may take it now: a reason it has not is current (a started one is not)


def _text(value) -> str:
    """A field the contract needs as text, or "" (a free-form field may hold anything)."""
    return value.strip() if isinstance(value, str) else ""


def _pair(agent, model) -> str:
    """`agent model`, the model's provider folded away and a script's folder dropped: what a card says."""
    model = str(model or "").replace("\\", "/").rsplit("/", 1)[-1]
    return " ".join(x for x in (str(agent or "").strip(), model.strip()) if x)


def _pr(task: dict) -> str:
    """The PR link a task carries in its field `pr`; "" when it has none."""
    value = task["fields"].get("pr")
    if isinstance(value, dict):
        value = value.get("url")
    return _text(value)


def _bundles(store: Store) -> dict:
    """The installed bundles (`_echo/bundles.json`); empty when it cannot be read."""
    try:
        data = json.loads((store.echo / "bundles.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _missing_view(store: Store, bundles: dict) -> str:
    """Why the runner gives no view: the bundle absent, installed but too old to deliver `runner_lib/live.py`, or
    that module failing to load."""
    if "runner" not in bundles:
        return "no runner: its step runs by hand"
    if not (store.echo / "scripts" / "runner_lib" / "live.py").exists():
        return "the runner bundle is too old to show its runs: `python _echo/echo.py bundle upgrade runner`"
    return "the runner view could not be read (`runner_lib/live.py`): see `run problems`"


def _optional(read, default):
    """`read()` or `default` when the database is older than the table it reads (the reporter writes nothing)."""
    try:
        return read()
    except sqlite3.Error:
        return default


def _snapshot(db, ids: set[int]):
    """The runner's live picture (`runner_lib.live.snapshot`) or None when the bundle gives no view."""
    try:
        from runner_lib.live import snapshot
    except ImportError:
        return None
    return snapshot(db, ids)


def _first_line(text) -> str:
    return next((line.strip() for line in str(text or "").splitlines() if line.strip()), "")


def _short(text, limit: int = 120) -> str:
    """The first line, cut on a word at `limit`: a card is one line, a long task reason is not."""
    text = _first_line(text)
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:.")
    return (cut or text[:limit]) + "…"


class _View:
    """The store's current facts as the cards share them: a status is read once, the suspension map and its syncs
    are explained in one place, the exclusion view says who holds a key."""

    def __init__(self, store: Store, live: dict, suspended: dict[int, set[int]], syncs: dict[int, int],
                 exclusion):
        self.store = store
        self.live = live
        self.suspended = suspended
        self.syncs = syncs
        self.exclusion = exclusion
        self._status: dict[int, str | None] = {}

    def status(self, tid: int) -> str | None:
        if tid not in self._status:
            self._status[tid] = self.store.status_of(tid)
        return self._status[tid]

    def deps_done(self, task: dict) -> bool:
        return all(self.status(d) == "done" for d in task["deps"])

    def open_deps(self, task: dict) -> list[int]:
        return [d for d in task["deps"] if self.status(d) != "done"]

    def dropped(self, task: dict) -> list[int]:
        return [d for d in task["deps"] if self.status(d) == "dropped"]

    def suspended_root(self, tid: int) -> int | None:
        return next((root for root, members in self.suspended.items() if tid in members), None)

    def suspended_deps(self, task: dict) -> list[int]:
        """The chains the task waits on through a dependency that is not done."""
        open_deps = set(self.open_deps(task))
        return sorted(root for root, members in self.suspended.items() if open_deps & members)

    def sync_text(self, root: int) -> str:
        return f" for sync #{self.syncs[root]}" if root in self.syncs else ""

    def exclusion_wait(self, tid: int) -> str:
        """Why an exclusion key of the task may not go now, the store's current view: "dev held by chain #5"."""
        if self.exclusion is None:
            return ""
        wait = self.exclusion.waits(tid)
        if not wait:
            return ""
        text = _text(wait.get("text"))
        return text[len("waits for "):] if text.startswith("waits for ") else text

    def runner_wait(self, tid: int) -> str:
        """The runner's last `waiting` reason for the task, when it is a current one (live.py keeps only those)."""
        return _text(self.live.get("waiting", {}).get(tid))


def _task(unit: dict, ref) -> dict | None:
    """The unit's task `ref` names (a field, an id); None when it is not one of the unit's tasks."""
    if not isinstance(ref, int) or isinstance(ref, bool):
        return None
    return next((t for t in unit["tasks"] if t["id"] == ref), None)


def _units(store: Store) -> list[dict]:
    """Every unit in flight: a released chain as its root and its tasks, then every task outside any chain.
    [{root, tasks, released}]."""
    units, in_chain = [], set()
    for root in store.live_chains():
        ids = sorted(store.members(root))
        in_chain |= set(ids)
        units.append({"root": root, "tasks": store.briefs(ids), "released": True})
    for tid in _optional(store.active, []):
        if tid in in_chain:
            continue
        units.append({"root": tid, "tasks": store.briefs([tid]), "released": False})
    return [u for u in units if u["tasks"]]


def _root(unit: dict) -> dict:
    return _task(unit, unit["root"]) or unit["tasks"][0]


def _unit_chain(unit: dict) -> str | None:
    """The unit's branch: the root's own field, else along its merge lineage (land -> merge-dev), never a member's
    that came in from another chain. A task outside any chain has none: it is its own unit."""
    if not unit["released"]:
        return None
    seen, task = set(), _root(unit)
    while task is not None and task["id"] not in seen:
        seen.add(task["id"])
        chain = _text(task["fields"].get("chain"))
        if chain:
            return chain
        task = _task(unit, task["fields"].get("merge"))
    return None


def _chain_end(unit: dict) -> dict | None:
    """The unit's chain-end: the one the root's merge task depends on (its PR is the one into dev), not simply the
    first one in the unit (a prerequisite chain's chain-end is not this unit's)."""
    root = _root(unit)
    merge = _task(unit, root["fields"].get("merge"))
    if merge is None and root["type"] == "merge-dev":
        merge = root
    if merge is not None:
        for dep in merge["deps"]:
            task = _task(unit, dep)
            if task is not None and task["type"] == "chain-end":
                return task
    chain = _text(root["fields"].get("chain"))
    return next((t for t in unit["tasks"] if t["type"] == "chain-end"
                 and (not chain or _text(t["fields"].get("chain")) == chain)), None)


def _chain_name(chain: str) -> str:
    """`chain/status-core` -> `status-core`: the name a hold and a card say."""
    return chain.rstrip("/").rsplit("/", 1)[-1] or chain


def _name(unit: dict, chain: str | None) -> str:
    """The chain's name from its field (chain/status-core -> status-core) and its root's title, once each; a task
    outside any chain is its own title."""
    title = _text(_root(unit)["title"]) or f"#{unit['root']}"
    if not chain:
        return title
    name = _chain_name(chain)
    return title if name == title else f"{name} · {title}"


def _link(unit: dict, primary: dict | None) -> str:
    """The unit's PR: the step's own, the work a check/tests step is about, the chain-end's (the PR into dev), the
    root's. Another task's PR is never the unit's: an empty link stays empty until one of those opens its PR."""
    work = _task(unit, primary["fields"].get(WORK_FIELD)) if primary is not None else None
    for task in (primary, work, _chain_end(unit), _root(unit)):
        if task is not None:
            link = _pr(task)
            if link:
                return link
    return ""


def _done_total(tasks: list[dict]) -> tuple[int, int]:
    """Tasks done over the tasks still of the plan: a dropped task is no longer counted in either."""
    planned = [t for t in tasks if t["status"] != "dropped"]
    return sum(t["status"] == "done" for t in planned), len(planned)


def _primary(view: _View, tasks: list[dict], runs: dict) -> dict | None:
    """The task that is the unit's step now: one that runs, else a blocked one, else one started and between runs,
    else an open one whose deps are done, else the open one closest to its deps."""
    running = [t for t in tasks if t["id"] in runs]
    if running:
        return min(running, key=lambda t: t["id"])
    pending = [t for t in tasks if t["status"] not in FINISHED]
    blocked = [t for t in pending if t["status"] == "blocked"]
    if blocked:
        return min(blocked, key=lambda t: t["id"])
    started = [t for t in pending if t["status"] in RUNNING]
    if started:
        return min(started, key=lambda t: t["id"])
    ready = [t for t in pending if view.deps_done(t)]
    if ready:
        return min(ready, key=lambda t: t["id"])
    return min(pending, key=lambda t: (len(view.open_deps(t)), t["id"])) if pending else None


def _blocked_reason(store: Store, tid: int) -> str:
    """The reason of the task's last move to blocked, its first line; "" when none was written."""
    for entry in reversed(_optional(lambda: store.log(tid), [])):
        if entry.get("event") == "moved" and entry.get("new") == "blocked":
            return _short(entry.get("reason"))
    return ""


def _waiters(view: _View, unit: dict) -> list[tuple[dict, str]]:
    """The tasks the runner could act on now that are waiting, each with its current reason: a free exclusion key
    held by someone, or the runner's own last reason (a slot, a usage limit). A downstream task merely queued
    behind its deps, a started one between runs, and a finished one are not waiting now."""
    if not view.live.get("alive"):
        return []
    running = view.live.get("runs", {})
    out = []
    for task in sorted(unit["tasks"], key=lambda t: t["id"]):
        if task["status"] not in WAITING or task["id"] in running or not view.deps_done(task):
            continue
        reason = view.exclusion_wait(task["id"]) or view.runner_wait(task["id"])
        if reason:
            out.append((task, reason))
    return out


def _why(view: _View, task: dict) -> str:
    """Why the task does not run now, in plain words: current dependency and suspension facts first, then the key it
    waits for or the runner's own reason, then the runner itself. A fact of an earlier step is never ahead of one
    that is true now."""
    root = view.suspended_root(task["id"])
    if root is not None:
        return "chain suspended" + view.sync_text(root)
    dropped = view.dropped(task)
    if dropped:
        return "dep " + ", ".join(f"#{d}" for d in dropped) + " dropped: the unit cannot go on"
    roots = view.suspended_deps(task)
    if roots:
        return "deps wait for suspended chain " + ", ".join(f"#{root}" for root in roots)
    open_deps = view.open_deps(task)
    if open_deps:
        return "deps not done: " + ", ".join(f"#{d}" for d in open_deps)
    if view.live.get("view"):
        return view.live["view"]
    if view.live.get("runs_unavailable"):
        return "the runner runs, but its runs cannot be read: upgrade the runner bundle"
    key = view.exclusion_wait(task["id"])
    if key:
        return key
    runner = view.runner_wait(task["id"])
    if runner:
        return runner
    if not view.live.get("alive"):
        return "the runner is not running"
    if view.status(task["id"]) in RUNNING:
        return "waits for the runner to continue it"
    return "the runner has not taken it yet"


def _now(view: _View, tasks: list[dict], primary: dict | None, waiters: list[tuple[dict, str]]) \
        -> tuple[str, str]:
    """The card's one line: the step now, then what happens (`#N идёт`, `#N blocked: ...`, `#N ждёт: ...`). Every
    task that is running, blocked or waiting now is named, so two parallel steps are both visible."""
    live = view.live
    runs = live.get("runs", {}) if live.get("alive") else {}
    parts = []
    for task in sorted((t for t in tasks if t["id"] in runs), key=lambda t: t["id"]):
        run = runs[task["id"]]
        pair = _pair(run.get("agent"), run.get("model"))
        minutes = int(run.get("minutes") or 0)
        took = f"{minutes}m" if minutes else "<1m"
        parts.append(f"#{task['id']} идёт" + (f" · {pair}, {took}" if pair else f" · {took}"))
    for task in sorted((t for t in tasks if t["status"] == "blocked"), key=lambda t: t["id"]):
        parts.append(f"#{task['id']} blocked: {_blocked_reason(view.store, task['id']) or 'blocked'}")
    parts += [f"#{task['id']} ждёт: {reason}" for task, reason in waiters]
    if primary is None:
        return "done", ""
    if not parts:
        parts.append("ждёт: " + _why(view, primary))
    return STEP_WORDS.get(primary["type"], primary["type"]), " · ".join(parts)


def _stage(primary: dict | None, unit: dict, bundles: dict) -> str | None:
    """The stage the card goes under; None when another bundle owns it (a release with matt-flow installed)."""
    if primary is None:
        return "work"
    owner = CARD_OWNERS.get(primary["type"])
    if owner and owner in bundles and not unit["released"]:
        return None
    return STAGE_WORDS.get(primary["type"], "work")


def _holds(view: _View, unit: dict, chain: str | None, waiters: list[tuple[dict, str]]) -> list[str]:
    """What holds this unit: its chain suspended (for a sync), a blocked task, a dropped dependency or a dependency
    of a suspended chain, and each current wait with its task id (never an anonymous stage reason)."""
    holds = []
    root = view.suspended_root(unit["root"])
    if root is not None:
        holds.append(f"chain {_chain_name(chain) if chain else _name(unit, chain)} suspended" + view.sync_text(root))
    for task in sorted(unit["tasks"], key=lambda t: t["id"]):
        if task["status"] in FINISHED:
            continue
        if task["status"] == "blocked":
            holds.append(f"#{task['id']} blocked")
        dropped = view.dropped(task)
        if dropped:
            holds.append(f"#{task['id']} waits on dropped dep " + ", ".join(f"#{d}" for d in dropped)
                         + ": the unit cannot go on")
        roots = [r for r in view.suspended_deps(task) if r != unit["root"]]
        if roots:
            holds.append(f"#{task['id']} waits for suspended chain " + ", ".join(f"#{r}" for r in roots))
    holds += [f"#{task['id']} waits: {reason}" for task, reason in waiters]
    return holds


def _stage_holds(live: dict) -> list[str]:
    """What keeps the stage's steps from running at all: no runner view, runs that cannot be read, a stopped
    runner. A reason for one task is on that unit's card, with its id."""
    if live.get("view"):
        return [live["view"]]
    if live.get("runs_unavailable"):
        return ["the runner runs, but its runs cannot be read: upgrade the runner bundle"]
    if not live.get("alive"):
        return ["the runner is not running"]
    return []


def _report(store: Store, live: dict | None) -> list[dict]:
    bundles = _bundles(store)
    suspended = _optional(store.suspended, {})
    syncs = _optional(store.syncs, {})
    exclusion = _optional(store.exclusion, None)
    units = _units(store)
    if live is None:
        ids = {t["id"] for unit in units for t in unit["tasks"]}
        live = _snapshot(store.db, ids) or {"alive": False, "runs": {}, "waiting": {}, "limits": {},
                                            "view": _missing_view(store, bundles)}
    view = _View(store, live, suspended, syncs, exclusion)
    stages: dict[str, list[dict]] = {"work": [], "dev": [], "staging": []}
    holds: dict[str, list[str]] = {"work": [], "dev": [], "staging": []}
    for unit in units:
        runs = live.get("runs", {}) if live.get("alive") else {}
        primary = _primary(view, unit["tasks"], runs)
        stage = _stage(primary, unit, bundles)
        if stage is None:
            continue
        chain = _unit_chain(unit)
        waiters = _waiters(view, unit)
        state, detail = _now(view, unit["tasks"], primary, waiters)
        done, total = _done_total(unit["tasks"])
        item = {"id": f"#{unit['root']}", "title": _name(unit, chain), "progress": {"done": done, "total": total},
                "state": state, "detail": detail}
        if _text(chain):
            item["branch"] = chain
        link = _link(unit, primary)
        if link:
            item["link"] = link
        stages[stage].append(item)
        holds[stage] += _holds(view, unit, chain, waiters)
    reports = []
    for stage in ("work", "dev", "staging"):
        if not stages[stage]:
            continue
        mine = holds[stage] + _stage_holds(live)
        reports.append({"stage": stage, "items": stages[stage], "holds": list(dict.fromkeys(mine))})
    return reports


def report(store: Store, live: dict | None = None) -> list[dict]:
    """The `echo:status` reports: stage `work` (the units in work), `dev` (a chain going through the merge into dev)
    and `staging` (a release, when no workflow's reporter owns it). `store` is opened as the person sees it (no
    task-run scope). `live`: the runner's snapshot; read from the store's database when not given.

    The store is read in one short transaction: a run ending while the picture is drawn cannot mix a started run with
    a task that has already moved on."""
    db = store.db
    begun = False
    try:
        db.execute("BEGIN")  # one snapshot; a read transaction, never a write
        begun = True
    except sqlite3.Error:
        pass
    try:
        return _report(store, live)
    finally:
        if begun:
            try:
                db.rollback()
            except sqlite3.Error:
                pass
