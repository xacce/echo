"""The links of tasks and tests: what the owner catalog (the git store tests:owners) holds, one file per task.

A record says which tests belong to a task and where they came from: `task` (the task the file is for: the file is
named by it and says the same), `tests` (every id linked to it, its own and those it was given), the bases a link
stands on - `created` (each id it made -> the commit the hand-in found it at, written once: a repeated hand-in adds the
newer ids and changes no older one), `required` (ids a preparation task gave it to run, e.g. a repair) and `selected`
(ids the agent picked for its task) - `roots` (the roots of the chains going that held it when it was handed in: a
closed chain's root stays, so the link outlives the chain), `areas` (the task's areas) and, in a file written before
roots, `chain` (the chain's branch). base.json lists the tests that were there before the catalog: {"tests": [ID,
...]}, with no owner.

This module holds the record's shape, the bases and how a row reads. A test a record lists but does not `created` -
bound for a repair, picked, or base - keeps the author it had: tying a test to a task never rewrites who made it. A
test is new for a task by its id, never by the file it lies in: an id another task's record holds, or one already in
its file at the task's base, is not its.
"""
BASES = ("created", "required", "selected")  # why a test is linked to a task: made at a hand-in, given, picked


def problem(rec, name: str, base: str = "base") -> str | None:
    """Why `rec` (of the catalog file `name`) is no link record: not an object, no `tests` list of ids, no `task` equal
    to the file's name (base.json has none), a `required`, `selected`, `roots`, `areas`, `created` or `chain` of the
    wrong kind. None when it is one (a file from before `roots` and `created` is one too)."""
    if not isinstance(rec, dict):
        return "not an object"
    tests = rec.get("tests")
    if not (isinstance(tests, list) and all(isinstance(t, str) for t in tests)):
        return 'no "tests": [ID, ...]'
    if name != base:
        if not isinstance(rec.get("task"), int) or isinstance(rec.get("task"), bool):
            return '"task": the id of the task the file is named by'
        if not name.isdigit() or rec["task"] != int(name):
            return f'"task" {rec["task"]} is not the file\'s task ({name}.json)'
    for key in ("required", "selected"):
        ids = rec.get(key, [])
        if not (isinstance(ids, list) and all(isinstance(i, str) for i in ids)):
            return f'"{key}": [ID, ...]'
    roots = rec.get("roots", [])
    if not (isinstance(roots, list) and all(isinstance(r, int) and not isinstance(r, bool) for r in roots)):
        return '"roots": [ROOT, ...]'
    if not (isinstance(rec.get("areas", []), list) and all(isinstance(a, str) for a in rec.get("areas", []))):
        return '"areas": [AREA, ...]'
    made = rec.get("created", {})
    if not (isinstance(made, dict) and all(isinstance(k, str) and isinstance(v, str) and v for k, v in made.items())):
        return '"created": {ID: COMMIT, ...}'
    if rec.get("chain") is not None and not isinstance(rec["chain"], str):
        return '"chain": the branch of the chain'
    have = set(tests)
    if not set(made) <= have:
        return '"created": an id the record\'s "tests" does not list'
    for key in ("required", "selected"):
        if not set(rec.get(key, [])) <= have:
            return f'"{key}": an id the record\'s "tests" does not list'
    return None


def record(task: int, tests, created: dict | None = None, required=(), selected=(), areas=(), roots=(),
           chain: str | None = None) -> dict:
    """One task's record: its tests, the bases they are linked on, its areas and the roots of its chains. An id a base
    names but `tests` does not hold is dropped; a `created` without a commit is no link and is dropped."""
    tests = sorted(set(tests))
    have = set(tests)
    made = {i: c for i, c in sorted((created or {}).items()) if i in have and isinstance(c, str) and c}
    out = {"task": task, "roots": sorted({int(r) for r in roots}), "areas": sorted(set(areas)), "tests": tests}
    if made:
        out["created"] = made
    for key, ids in (("required", required), ("selected", selected)):
        kept = sorted(set(ids) & have)
        if kept:
            out[key] = kept
    if chain:
        out["chain"] = chain
    return out


def created(old: dict | None, task: int, listed, new, commit: str, areas=(), roots=()) -> dict:
    """The task's record after a hand-in: the ids it made (`new`) join `tests` and `created` at `commit`; an id
    already there keeps the commit it was first found at, so a repeated hand-in rewrites no creator and no time. An
    id without a commit is not recorded as made. `listed`: every id the adapters list now - a test no longer listed
    leaves the record and its bases. `areas` and `roots` grow with what the hand-in tells; the branch of a record
    written before roots (`chain`) is kept, a new record has roots only."""
    old = old or {}
    have = set(old.get("tests") or [])
    tests = (have | set(new)) & set(listed)
    made = dict(old.get("created") or {})
    for i in sorted(set(new) & tests):
        if commit:
            made.setdefault(i, commit)
    return record(task, tests, made, old.get("required") or [], old.get("selected") or [],
                  set(old.get("areas") or []) | set(areas), set(old.get("roots") or []) | set(roots),
                  old.get("chain"))


def bound(old: dict | None, task: int, ids, chain: str | None = None) -> dict:
    """The task's record after binding `ids` to it: they are its `required` tests, never its `created` ones (binding
    makes a test the task's to run, not its own work: the author stays the record that made it)."""
    old = old or {}
    return record(task, set(old.get("tests") or []) | set(ids), old.get("created"),
                  set(old.get("required") or []) | set(ids), old.get("selected") or [], old.get("areas") or [],
                  old.get("roots") or [], chain or old.get("chain"))


def basis(rec: dict, tid: str) -> str | None:
    """Why the record links this test: `created` (it made it), `required` (it was given it) or `selected` (it picked
    it); None for a file from before the bases, which only says the task holds the test."""
    for key in BASES:
        if key == "created":
            if tid in (rec.get("created") or {}):
                return key
        elif tid in (rec.get(key) or []):
            return key
    return None


def author(rec: dict, tid: str) -> int | None:
    """The task that made this test, as the record says it; None when the record only holds it (required, selected, or
    a file from before `created`): the author is unknown, never this task by default."""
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
    """One row per linked test, `base`'s too (no owner): the id, the task the link is with, its author (the task whose
    record `created` it - any record's, so a task given a test another made shows that one; None when no record made
    it), the basis of the link, the chain's branch or roots, the areas and the commit it was made at."""
    makers = {}
    for name, rec in cat.items():
        if name != base and isinstance(rec.get("task"), int):
            for tid, commit in (rec.get("created") or {}).items():
                makers.setdefault(tid, (rec["task"], commit))
    out = []
    for name, rec in cat.items():
        mine = name != base
        if mine and not matches(rec, task, roots, chain, areas):
            continue
        if not mine and (task is not None or roots or chain or areas):
            continue  # a filter asks about an owner: base's tests have none
        out += [{"id": tid, "task": rec.get("task") if mine else None,
                 "author": makers[tid][0] if mine and tid in makers else None,
                 "basis": basis(rec, tid) if mine else None,
                 "chain": rec.get("chain") if mine else None,
                 "roots": roots_of(rec) if mine else [], "areas": list(rec.get("areas") or []) if mine else [],
                 "commit": makers[tid][1] if mine and tid in makers else None} for tid in rec["tests"]]
    out.sort(key=lambda r: (r["id"], r["task"] or 0))
    return out


def place(row: dict) -> str:
    """Where a row's link is: the chains' roots as task ids, or the branch of a record from before roots."""
    roots = row.get("roots") or []
    if roots:
        return ("root #" if len(roots) == 1 else "roots #") + ", #".join(str(r) for r in roots)
    return row.get("chain") or "-"


def line(row: dict) -> str:
    """A row as `tests owners` prints it: the test, its task, where its chain is, its areas, and what the record says
    of the link: the commit it was made at (whose record made it), and `required` or `selected` for a test the task
    was only given or picked."""
    if row["task"] is None:
        return f"{row['id']}  base"
    out = f"{row['id']}  #{row['task']}  {place(row)}  {', '.join(row['areas']) or '-'}"
    if row.get("commit"):
        out += f"  {row['commit'][:10]}"
    if row.get("basis") in ("required", "selected"):
        out += f"  {row['basis']}"
    return out
