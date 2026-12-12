"""The tasks bundle's `echo:status` report (docs/design/status.md): every unit in work as one card.

A unit is a chain in flight (the released root and everything it depends on) or a task outside any chain: both the
same card. The card says its name and title, done/total, the step now, what runs, what waits and why, and its PR
link. A chain still going through the merge into dev (merge-dev, post-merge-tests, land) is reported under stage
`dev`; a finished chain is not reported. A release is a workflow's own card (matt-flow reports it under `staging`);
tasks alone still gives it one there.

The task store gives the units, their statuses, deps, suspension, exclusion keys and PR fields; what runs and why a
step waits come from the runner's tables in the same database through `runner_lib.live` (bundle runner, when it is
installed). Read only: the reporter's store is opened without a write (see `Store(readonly=True)`), so a status run
writes nothing; a database from before a table existed reads that table as empty (a table that exists but fails is a
problem, never an empty view).

A workflow says how its types read through its `tasks.d` (`status_steps`, `status_stages`, `status_cards`,
`status_work_fields`, `status_merge_fields`); the tasks bundle carries the generic defaults. This view has no names
of a workflow baked in: a renamed type, a new phase or a card another reporter owns is a tasks.d entry.
"""
import json
import sqlite3

from .store import FINISHED, POOL, Store

RUNNING = ("work", "repeat")  # a step started and not ended (its session or its finish may be between runs)
WAITING = (POOL, *RUNNING)  # a current wait is worth showing whatever the status: reasons filter the rest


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


def _absent(read, table: str, default):
    """`read()` or `default` when the database is older than `table` (the reporter writes nothing). Any other read
    error is a fault of a table that exists: raised, so the block names it instead of hiding active work."""
    try:
        return read()
    except sqlite3.OperationalError as e:
        if Store.absent(e, table):
            return default
        raise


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
    """The store's current facts as the cards share them: a status comes from the briefs already read (a dep outside
    the unit is asked once), the suspension map and its syncs are explained in one place, the exclusion view says
    who holds a key, and the workflow's own type words/stages/fields are read once."""

    def __init__(self, store: Store, live: dict, suspended: dict[int, set[int]], syncs: dict[int, int],
                 exclusion, tasks: list[dict]):
        self.store = store
        self.live = live
        self.suspended = suspended
        self.syncs = syncs
        self.exclusion = exclusion
        workflow = store.workflow
        self.steps = workflow.status_steps
        self.stages = workflow.status_stages
        self.cards = workflow.status_cards
        self.roles = workflow.status_roles
        self.work_fields = workflow.status_work_fields or ("work",)
        self.merge_fields = workflow.status_merge_fields or ("merge",)
        self._status: dict[int, str | None] = {t["id"]: t["status"] for t in tasks}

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
        """Why an exclusion key of the task may not go now, the store's current view: "dev held by chain #5". The
        runner's own busy tasks are skipped, as the runner skips them, so the line never names a task it ignores."""
        if self.exclusion is None:
            return ""
        wait = self.exclusion.waits(tid, skip=set(self.live.get("runs", {})))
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
    """Every unit in flight: a released chain as its root and its tasks, then every task outside any chain (their
    briefs read in one batch). [{root, tasks, released}]."""
    units, in_chain = [], set()
    for root in _absent(store.live_chains, "chains", []):
        ids = sorted(store.members(root))
        in_chain |= set(ids)
        units.append({"root": root, "tasks": store.briefs(ids), "released": True})
    rest = [tid for tid in store.active() if tid not in in_chain]
    units += [{"root": task["id"], "tasks": [task], "released": False} for task in store.briefs(rest)]
    return [u for u in units if u["tasks"]]


def _root(unit: dict) -> dict:
    return _task(unit, unit["root"]) or unit["tasks"][0]


def _unit_chain(view: _View, unit: dict) -> str | None:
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
        merge = next((task["fields"].get(name) for name in view.merge_fields if task["fields"].get(name)), None)
        task = _task(unit, merge)
    return None


def _chain_end(view: _View, unit: dict) -> dict | None:
    """The unit's chain-end: the one the root's merge task depends on (its PR is the one into dev), found by the
    workflow's roles, never by a type name. Not simply the first such task in the unit (a prerequisite chain's is
    not this unit's)."""
    root = _root(unit)
    merge = next((_task(unit, root["fields"].get(name)) for name in view.merge_fields
                  if _task(unit, root["fields"].get(name)) is not None), None)
    if merge is None and view.roles.get(root["type"]) == "merge":
        merge = root
    if merge is not None:
        for dep in merge["deps"]:
            task = _task(unit, dep)
            if task is not None and view.roles.get(task["type"]) == "pr-into-dev":
                return task
    chain = _text(root["fields"].get("chain"))
    return next((t for t in unit["tasks"] if view.roles.get(t["type"]) == "pr-into-dev"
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


def _link(view: _View, unit: dict, primary: dict | None) -> str:
    """The unit's PR: the step's own, the work a check/tests step is about, the chain-end's (the PR into dev), the
    root's. Another task's PR is never the unit's: an empty link stays empty until one of those opens its PR."""
    work = None
    if primary is not None:
        work = next((_task(unit, primary["fields"].get(name)) for name in view.work_fields
                     if _task(unit, primary["fields"].get(name)) is not None), None)
    for task in (primary, work, _chain_end(view, unit), _root(unit)):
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
    for entry in reversed(_absent(lambda: store.log(tid), "log", [])):
        if entry.get("event") == "moved" and entry.get("new") == "blocked":
            return _short(entry.get("reason"))
    return ""


def _waiters(view: _View, unit: dict) -> list[tuple[dict, str]]:
    """The tasks the runner could act on now that are waiting, each with its current reason: a free exclusion key
    held by someone, or the runner's own last reason (a slot, a usage limit). A downstream task merely queued
    behind its deps, a started one between runs, a suspended chain and a finished one are not waiting now: the
    suspension is a fact of its own (it wins over an older wait), and a run stays on the line instead."""
    if not view.live.get("alive"):
        return []
    running = view.live.get("runs", {})
    out = []
    for task in sorted(unit["tasks"], key=lambda t: t["id"]):
        tid = task["id"]
        if task["status"] not in WAITING or tid in running or not view.deps_done(task):
            continue
        if view.suspended_root(tid) is not None:  # suspended: the chain's state is the current fact, not an old wait
            continue
        reason = view.exclusion_wait(tid) or view.runner_wait(tid)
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
    if not view.live.get("alive"):
        return "the runner is not running"  # stopped: its old runs are not "runs that cannot be read"
    if view.live.get("runs_unavailable"):
        return "the runner runs, but its runs cannot be read: upgrade the runner bundle"
    key = view.exclusion_wait(task["id"])
    if key:
        return key
    runner = view.runner_wait(task["id"])
    if runner:
        return runner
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
    return view.steps.get(primary["type"], primary["type"]), " · ".join(parts)


def _owns(store: Store, owner: str, bundles: dict) -> bool:
    """That bundle is installed and binds its own `echo:status` reporter: an older install without the binding must
    not swallow a card this view can give. It reads core's install record, `_echo/bundles.json`: an item
    `trigger:echo:status <script> ...` marked `bound`. A change to that record's format is a change here too."""
    record = bundles.get(owner)
    if not isinstance(record, dict):
        return False
    return any(k.startswith("trigger:echo:status ") and v == "bound"
               for k, v in (record.get("items") or {}).items())


def _delegated(view: _View, unit: dict, bundles: dict) -> str | None:
    """The stage a unit is reported under by another bundle, when any of its tasks names that bundle as its card's
    owner and the bundle binds its reporter; None when this view keeps the unit. Ownership is per unit, not per
    primary: a release with an open dep is still the workflow's card."""
    owners = {view.cards.get(t["type"]) for t in unit["tasks"]} - {None}
    owner = next((o for o in owners if _owns(view.store, o, bundles)), None)
    if owner is None:
        return None
    task = next((t for t in unit["tasks"] if view.cards.get(t["type"]) == owner), unit["tasks"][0])
    return view.stages.get(task["type"], "work")


def _stage(view: _View, primary: dict | None) -> str:
    """The stage this view reports the card under."""
    return view.stages.get(primary["type"], "work") if primary is not None else "work"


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
    """What keeps the stage's steps from running at all: no runner view, a stopped runner, runs that cannot be read.
    One decision, in one order: a stopped runner is never described as one whose details are merely unavailable."""
    if live.get("view"):
        return [live["view"]]
    if not live.get("alive"):
        return ["the runner is not running"]
    if live.get("runs_unavailable"):
        return ["the runner runs, but its runs cannot be read: upgrade the runner bundle"]
    return []


def _report(store: Store, live: dict | None) -> list[dict]:
    bundles = _bundles(store)
    suspended = store.suspended()
    syncs = store.syncs()
    exclusion = store.exclusion()
    units = _units(store)
    if live is None:
        ids = {t["id"] for unit in units for t in unit["tasks"]}
        live = _snapshot(store.db, ids) or {"alive": False, "runs": {}, "waiting": {}, "limits": {},
                                            "view": _missing_view(store, bundles)}
    view = _View(store, live, suspended, syncs, exclusion, [t for unit in units for t in unit["tasks"]])
    stages: dict[str, list[dict]] = {"work": [], "dev": [], "staging": []}
    holds: dict[str, list[str]] = {"work": [], "dev": [], "staging": []}
    for unit in units:
        runs = live.get("runs", {}) if live.get("alive") else {}
        primary = _primary(view, unit["tasks"], runs)
        chain = _unit_chain(view, unit)
        waiters = _waiters(view, unit)
        delegated = _delegated(view, unit, bundles)
        if delegated is not None:  # another bundle reports the card; its holds stay this view's facts
            holds[delegated] += _holds(view, unit, chain, waiters)
            continue
        stage = _stage(view, primary)
        state, detail = _now(view, unit["tasks"], primary, waiters)
        done, total = _done_total(unit["tasks"])
        item = {"id": f"#{unit['root']}", "title": _name(unit, chain), "progress": {"done": done, "total": total},
                "state": state, "detail": detail}
        if _text(chain):
            item["branch"] = chain
        link = _link(view, unit, primary)
        if link:
            item["link"] = link
        stages[stage].append(item)
        holds[stage] += _holds(view, unit, chain, waiters)
    reports = []
    for stage in ("work", "dev", "staging"):
        if not stages[stage] and not holds[stage]:
            continue  # a delegated unit leaves its holds here, with no card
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
