"""The links of tasks and tests: what the owner catalog (the git store tests:owners) holds, one file per task.

A record says which tests belong to a task and where they came from: `task` (the task the file is for), `tests`
(every id linked to it, its own and those it was given), `created` (each id it made -> the commit the hand-in found
it at, written once: a repeated hand-in adds the newer ids and changes no older one), `roots` (the roots of the chains
it was handed in in, a closed chain's too, so the link outlives the chain) and `areas` (the task's areas); a file
written before `roots` has `chain`, the chain's branch, instead. base.json lists the tests that were there before the
catalog: {"tests": [ID, ...]}, with no owner.

Three bases link a test to a task: `created` (a hand-in found a new id), `required` (a preparation task gave an
existing test to the chain) and `selected` (the agent picked an existing test for its task). This module holds the
record's shape and the `created` link. A test a record lists but does not `created` - bound for a repair, or base -
keeps the author it had: tying a test to a task never rewrites who made it. A test is new for a task by its id, never
by the file it lies in: an id another task's record holds, or one the branch only brought in with a merge, is not its.
"""


def problem(rec) -> str | None:
    """Why `rec` is no link record: not an object, no `tests` list of ids, a `task`, `roots`, `areas`, `created` or
    `chain` of the wrong kind. None when it is one (a file from before `roots` and `created` is one too)."""
    if not isinstance(rec, dict):
        return "not an object"
    tests = rec.get("tests")
    if not (isinstance(tests, list) and all(isinstance(t, str) for t in tests)):
        return 'no "tests": [ID, ...]'
    if "task" in rec and (not isinstance(rec["task"], int) or isinstance(rec["task"], bool)):
        return '"task": the id of the task the file is for'
    roots = rec.get("roots", [])
    if not (isinstance(roots, list) and all(isinstance(r, int) and not isinstance(r, bool) for r in roots)):
        return '"roots": [ROOT, ...]'
    if not (isinstance(rec.get("areas", []), list) and all(isinstance(a, str) for a in rec.get("areas", []))):
        return '"areas": [AREA, ...]'
    made = rec.get("created", {})
    if not (isinstance(made, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in made.items())):
        return '"created": {ID: COMMIT, ...}'
    if rec.get("chain") is not None and not isinstance(rec["chain"], str):
        return '"chain": the branch of the chain'
    return None


def record(task: int, tests, created: dict | None = None, areas=(), roots=(), chain: str | None = None) -> dict:
    """One task's record: its tests, the ones it created with their commits, its areas and the roots of its chains."""
    tests = sorted(set(tests))
    made = {i: c for i, c in sorted((created or {}).items()) if i in set(tests)}
    out = {"task": task, "roots": sorted({int(r) for r in roots}), "areas": sorted(set(areas)), "tests": tests}
    if made:
        out["created"] = made
    if chain:
        out["chain"] = chain
    return out


def created(old: dict | None, task: int, listed, new, areas=(), roots=(), commit: str | None = None,
            chain: str | None = None) -> dict:
    """The task's record after a hand-in: the ids it made (`new`) join `tests` and `created` at `commit`; an id
    already there keeps the commit it was first found at, so a repeated hand-in rewrites no creator and no time.
    `listed`: every id the adapters list now - a test no longer listed leaves the record. `areas` and `roots` grow
    with what the hand-in tells; `chain` is the branch of a record written before roots (kept, never invented)."""
    old = old or {}
    have = set(old.get("tests") or [])
    tests = (have | set(new)) & set(listed)
    made = dict(old.get("created") or {})
    for i in sorted(set(new) & tests):
        made.setdefault(i, commit)
    return record(task, tests, made, set(old.get("areas") or []) | set(areas),
                  set(old.get("roots") or []) | set(roots), chain or old.get("chain"))


def bound(old: dict | None, task: int, ids, chain: str | None = None) -> dict:
    """The task's record after binding `ids` to it: they are its tests, never its `created` ones (binding makes a test
    the task's, not its own work: the author stays the record that made it)."""
    old = old or {}
    return record(task, set(old.get("tests") or []) | set(ids), old.get("created"), old.get("areas") or [],
                  old.get("roots") or [], chain or old.get("chain"))


def author(rec: dict, tid: str) -> int | None:
    """The task that made this test, as the record says it; None when the record only holds it (bound, or a file from
    before `created`): the author is unknown, never this task by default."""
    return rec.get("task") if tid in (rec.get("created") or {}) else None


def commit_of(rec: dict, tid: str) -> str | None:
    """The commit the hand-in found this test at; None when the record does not say it made it."""
    return (rec.get("created") or {}).get(tid)


def roots_of(rec: dict) -> list[int]:
    """The chains the record was handed in in: their roots, closed ones too."""
    return [r for r in rec.get("roots") or [] if isinstance(r, int) and not isinstance(r, bool)]


def matches(rec: dict, task: int | None = None, roots=(), chain: str | None = None, areas=()) -> bool:
    """Whether the record answers the filters: the task it is for, the chain roots it was handed in in (every one),
    the branch of a record from before roots (CHAIN or chain/CHAIN), the areas it has (every one)."""
    if task is not None and rec.get("task") != task:
        return False
    if not set(roots) <= set(roots_of(rec)):
        return False
    if chain and rec.get("chain") not in (chain, f"chain/{chain}"):
        return False
    return not areas or all(a in (rec.get("areas") or []) for a in areas)


def rows(cat: dict[str, dict], base: str, task: int | None = None, roots=(), chain: str | None = None,
         areas=()) -> list[dict]:
    """One row per linked test, `base`'s too (no owner): the id, the task the link is with, its author (None when the
    record only holds it), the chain's branch or roots, the areas and the commit it was made at."""
    out = []
    for name, rec in cat.items():
        mine = name != base
        if mine and not matches(rec, task, roots, chain, areas):
            continue
        if not mine and (task is not None or roots or chain or areas):
            continue  # a filter asks about an owner: base's tests have none
        out += [{"id": tid, "task": rec.get("task") if mine else None,
                 "author": author(rec, tid) if mine else None, "chain": rec.get("chain") if mine else None,
                 "roots": roots_of(rec) if mine else [], "areas": list(rec.get("areas") or []) if mine else [],
                 "commit": commit_of(rec, tid) if mine else None} for tid in rec["tests"]]
    out.sort(key=lambda r: (r["id"], r["task"] or 0))
    return out


def place(row: dict) -> str:
    """Where a row's link is: the chains' roots, or the branch of a record from before roots."""
    roots = row.get("roots") or []
    if roots:
        return ("root " if len(roots) == 1 else "roots ") + ", ".join(str(r) for r in roots)
    return row.get("chain") or "-"


def line(row: dict) -> str:
    """A row as `tests owners` prints it: the test, its task, where its chain is, its areas and, for one the task made,
    the commit."""
    if row["task"] is None:
        return f"{row['id']}  base"
    return (f"{row['id']}  #{row['task']}  {place(row)}  {', '.join(row['areas']) or '-'}"
            + (f"  {row['commit'][:10]}" if row.get("commit") else ""))
