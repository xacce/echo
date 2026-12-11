"""The tasks bundle's `echo:status` report (docs/design/status.md): every unit in work as one card.

A unit is a chain in flight (the released root and everything it depends on) or a task outside any chain: both the
same card. The card says its name and done/total, the step now (work, tests, owner check, hand-in, merge), what runs
(task, agent and model, minutes), what waits and why, and its PR link. A chain whose step now is the merge into dev
is reported under stage `dev`; every other unit under `work`. A finished chain is not reported.

The task store gives the units, their statuses, deps, suspension and PR fields; what runs and why a step waits come
from the runner's tables in the same database through `runner_lib.live` (bundle runner, when it is installed). Read
only: the reporter's store is opened without a write (see `Store(readonly=True)`), so a status run writes nothing.
"""
import json

from .store import FINISHED, POOL, Store

STEP_WORDS = {
    "task": "work",
    "work": "work",
    "tests": "tests",
    "tests-slow": "tests",
    "owner-check": "owner check",
    "chain-end": "hand-in",
    "merge-dev": "merge",
    "release": "release",
    "sync": "sync",
}
RUNNING = ("work", "repeat")  # a step started and not ended (its session or finish may be between runs)


def _snapshot(db):
    """The runner's live picture (`runner_lib.live.snapshot`) or None when the bundle gives no view."""
    try:
        from runner_lib.live import snapshot
    except ImportError:
        return None
    return snapshot(db)


def _missing_view(store: Store) -> str:
    """Why the runner gives no view: the bundle absent, installed but too old to deliver `runner_lib/live.py`, or
    that module failing to load."""
    try:
        record = json.loads((store.echo / "bundles.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        record = {}
    if "runner" not in record:
        return "no runner: its step runs by hand"
    if not (store.echo / "scripts" / "runner_lib" / "live.py").exists():
        return "the runner bundle is too old to show its runs: `python _echo/echo.py bundle upgrade runner`"
    return "the runner view could not be read (`runner_lib/live.py`): see `run problems`"


def _first_line(text) -> str:
    return next((line.strip() for line in str(text or "").splitlines() if line.strip()), "")


def _short(text, limit: int = 120) -> str:
    """The first line, cut on a word at `limit`: a card is one line, a long task reason is not."""
    text = _first_line(text)
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:.")
    return (cut or text[:limit]) + "…"


def _pr(task: dict) -> str:
    """The PR link a task carries in its field `pr`; "" when it has none."""
    value = task["fields"].get("pr")
    if isinstance(value, dict):
        value = value.get("url")
    return str(value or "").strip()


def _pair(agent, model) -> str:
    """`agent model`, the model's provider folded away and a script's folder dropped: what a card says."""
    model = str(model or "").replace("\\", "/").rsplit("/", 1)[-1]
    return " ".join(x for x in (str(agent or "").strip(), model.strip()) if x)


def _status(store: Store, tid: int) -> str | None:
    return store.status_of(tid)


def _deps_done(store: Store, task: dict) -> bool:
    return all(_status(store, d) == "done" for d in task["deps"])


def _open_deps(store: Store, task: dict) -> list[int]:
    return [d for d in task["deps"] if _status(store, d) != "done"]


def _dropped(store: Store, task: dict) -> list[int]:
    return [d for d in task["deps"] if _status(store, d) == "dropped"]


def _suspended_deps(store: Store, task: dict, suspended: dict[int, set[int]]) -> list[int]:
    """The chains a task waits on through a dependency that is not done."""
    open_deps = set(_open_deps(store, task))
    return sorted(root for root, members in suspended.items() if open_deps & members)


def _blocked_reason(store: Store, tid: int) -> str:
    """The reason of the task's last move to blocked, its first line; "" when none was written."""
    for entry in reversed(store.log(tid)):
        if entry.get("event") == "moved" and entry.get("new") == "blocked":
            return _short(entry.get("reason"))
    return ""


def _units(store: Store) -> list[dict]:
    """Every unit in flight: a released chain as its root and its tasks, then every task outside any chain.
    [{root, tasks, chain}] where `chain` is the field `chain` the unit's tasks carry (None for a lone task)."""
    units, in_chain = [], set()
    for root in store.live_chains():
        ids = sorted(store.members(root))
        in_chain |= set(ids)
        tasks = [store.brief(tid) for tid in ids]
        chain = next((t["fields"].get("chain") for t in tasks if t["fields"].get("chain")), None)
        units.append({"root": root, "tasks": tasks, "chain": chain})
    for tid in store.ids():
        if tid in in_chain:
            continue
        task = store.brief(tid)
        if task["status"] in (POOL, *RUNNING, "blocked") and not task["backlog"]:
            units.append({"root": tid, "tasks": [task], "chain": task["fields"].get("chain")})
    return units


def _done_total(tasks: list[dict]) -> tuple[int, int]:
    """Tasks done over the tasks still of the plan: a dropped task is no longer counted in either."""
    planned = [t for t in tasks if t["status"] != "dropped"]
    return sum(t["status"] == "done" for t in planned), len(planned)


def _primary(store: Store, tasks: list[dict], runs: dict) -> dict | None:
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
    ready = [t for t in pending if _deps_done(store, t)]
    if ready:
        return min(ready, key=lambda t: t["id"])
    return min(pending, key=lambda t: (len(_open_deps(store, t)), t["id"])) if pending else None


def _why(store: Store, task: dict, live: dict, suspended: dict[int, set[int]], syncs: dict[int, int]) -> str:
    """Why the task does not run now, in plain words: a suspended chain, no runner view, the runner's own reason
    (prepare's text, a usage limit), its dependencies (a dropped one is a hard stop), or the runner itself."""
    for root, members in suspended.items():
        if task["id"] in members:
            return "chain suspended" + (f" for sync #{syncs[root]}" if root in syncs else "")
    if live.get("view"):
        return live["view"]
    if task["id"] in live.get("waiting", {}):
        return live["waiting"][task["id"]]
    open_deps = _open_deps(store, task)
    if open_deps:
        dropped = _dropped(store, task)
        if dropped:
            return "dep " + ", ".join(f"#{d}" for d in dropped) + " dropped: the unit cannot go on"
        roots = _suspended_deps(store, task, suspended)
        if roots:
            return "deps wait for suspended chain " + ", ".join(f"#{root}" for root in roots)
        return "deps not done: " + ", ".join(f"#{d}" for d in open_deps)
    if not live.get("alive"):
        return "the runner is not running"
    if task["status"] in RUNNING:
        return "waits for the runner to continue it"
    return "the runner has not taken it yet"


def _now(store: Store, tasks: list[dict], primary: dict | None, live: dict,
         suspended: dict[int, set[int]], syncs: dict[int, int]) -> tuple[str, str]:
    """The card's one line: the step now, then what happens (`#N идёт`, `#N blocked: ...`, `ждёт: ...`)."""
    runs = live.get("runs", {}) if live.get("alive") else {}
    parts = []
    for task in sorted((t for t in tasks if t["id"] in runs), key=lambda t: t["id"]):
        run = runs[task["id"]]
        pair = _pair(run.get("agent"), run.get("model"))
        minutes = int(run.get("minutes") or 0)
        took = f"{minutes}m" if minutes else "<1m"
        parts.append(f"#{task['id']} идёт" + (f" · {pair}, {took}" if pair else f" · {took}"))
    for task in sorted((t for t in tasks if t["status"] == "blocked"), key=lambda t: t["id"]):
        parts.append(f"#{task['id']} blocked: {_blocked_reason(store, task['id']) or 'blocked'}")
    if primary is None:
        return "done", ""
    if not parts:
        parts.append("ждёт: " + _why(store, primary, live, suspended, syncs))
    return STEP_WORDS.get(primary["type"], primary["type"]), " · ".join(parts)


def _name(unit: dict) -> str:
    """The chain's name from its field (chain/status-core -> status-core), else the lone task's title."""
    chain = unit["chain"]
    if chain:
        return str(chain).rstrip("/").rsplit("/", 1)[-1] or str(chain)
    root = next((t for t in unit["tasks"] if t["id"] == unit["root"]), unit["tasks"][0])
    return root["title"]


def _link(unit: dict, primary: dict | None) -> str:
    """The unit's PR: the step's own, else the chain-end's (the PR into dev), else the root's. Another task's PR is
    not the unit's: an empty link stays empty until the chain end opens its PR."""
    order = (primary, next((t for t in unit["tasks"] if t["type"] == "chain-end"), None),
             next((t for t in unit["tasks"] if t["id"] == unit["root"]), None))
    return next((_pr(t) for t in order if t and _pr(t)), "")


def _item(store: Store, unit: dict, live: dict, suspended: dict[int, set[int]],
          syncs: dict[int, int]) -> tuple[dict, str]:
    """The unit's card as the core contract has it, and the stage it goes under (`work` or `dev`)."""
    runs = live.get("runs", {}) if live.get("alive") else {}
    primary = _primary(store, unit["tasks"], runs)
    done, total = _done_total(unit["tasks"])
    state, detail = _now(store, unit["tasks"], primary, live, suspended, syncs)
    item = {"id": f"#{unit['root']}", "title": _name(unit), "progress": {"done": done, "total": total},
            "state": state, "detail": detail}
    if unit["chain"]:
        item["branch"] = unit["chain"]
    link = _link(unit, primary)
    if link:
        item["link"] = link
    return item, "dev" if primary is not None and primary["type"] == "merge-dev" else "work"


def _unit_holds(store: Store, unit: dict, suspended: dict[int, set[int]], syncs: dict[int, int]) -> list[str]:
    """What holds this unit: its chain suspended (for a sync), a blocked task, a dropped dependency (a hard stop),
    or a dependency of a suspended chain."""
    holds = []
    if unit["root"] in suspended:
        holds.append(f"chain {_name(unit)} suspended"
                     + (f" for sync #{syncs[unit['root']]}" if unit["root"] in syncs else ""))
    for task in sorted(unit["tasks"], key=lambda t: t["id"]):
        if task["status"] in FINISHED:
            continue
        if task["status"] == "blocked":
            holds.append(f"#{task['id']} blocked")
        dropped = _dropped(store, task)
        if dropped:
            holds.append(f"#{task['id']} waits on dropped dep " + ", ".join(f"#{d}" for d in dropped)
                         + ": the unit cannot go on")
        roots = [root for root in _suspended_deps(store, task, suspended) if root != unit["root"]]
        if roots:
            holds.append(f"#{task['id']} waits for suspended chain " + ", ".join(f"#{root}" for root in roots))
    return holds


def _runner_holds(live: dict, ids: set[int]) -> list[str]:
    """What keeps steps from running at all: no runner view, a stopped runner, or the reason the runner last gave
    for a task of these units (a prepare's wait, a usage limit)."""
    if live.get("view"):
        return [live["view"]]
    if not live.get("alive"):
        return ["the runner is not running"]
    return ["the runner waits: " + why for why in dict.fromkeys(
        why for tid, why in live.get("waiting", {}).items() if tid in ids)]


def report(store: Store, live: dict | None = None) -> list[dict]:
    """The `echo:status` reports: stage `work` (the units in work) and stage `dev` (a chain whose step now is the
    merge into dev). `store` is opened as the person sees it (no task-run scope). `live`: the runner's snapshot; read
    from the store's database when not given."""
    suspended, syncs = store.suspended(), store.syncs()
    if live is None:
        live = _snapshot(store.db) or {"alive": False, "runs": {}, "waiting": {}, "view": _missing_view(store)}
    stages: dict[str, list[dict]] = {"work": [], "dev": []}
    holds: dict[str, list[str]] = {"work": [], "dev": []}
    ids: dict[str, set[int]] = {"work": set(), "dev": set()}
    for unit in _units(store):
        item, stage = _item(store, unit, live, suspended, syncs)
        stages[stage].append(item)
        ids[stage] |= {t["id"] for t in unit["tasks"]}
        holds[stage] += _unit_holds(store, unit, suspended, syncs)
    reports = []
    for stage in ("work", "dev"):
        if not stages[stage]:
            continue
        mine = holds[stage] + _runner_holds(live, ids[stage])
        reports.append({"stage": stage, "items": stages[stage], "holds": list(dict.fromkeys(mine))})
    return reports
