"""Sets: units resolved by `requires` into one compatible whole; the order of units and of contributions."""
import json
from pathlib import Path

from . import build, schema, stores, units
from .errors import EchoError


def closure(available: dict[str, units.Unit], roots: list[str]) -> list[str]:
    """Every unit `roots` need, in dependency order (a unit after what it requires; equal ones by name); core first."""
    need: set[str] = set()
    stack = list(roots)
    while stack:
        n = stack.pop()
        if n in need:
            continue
        if n not in available:
            raise EchoError(f"unit {n!r} is required but not available")
        need.add(n)
        stack += list(available[n].requires)
    need.add("core")
    return topo(need, {n: set(available[n].requires) for n in need})


def topo(names: set[str], after: dict[str, set[str]]) -> list[str]:
    done: list[str] = []
    placed: set[str] = set()
    pending = set(names)
    while pending:
        ready = sorted(n for n in pending if after.get(n, set()) & names <= placed)
        if not ready:
            raise EchoError(f"a cycle among: {', '.join(sorted(pending))}")
        n = ready[0]
        done.append(n)
        placed.add(n)
        pending.discard(n)
    if "core" in done:
        done.remove("core")
        done.insert(0, "core")
    if "local" in done:
        done.remove("local")
        done.append("local")
    return done


def point_dirs(members: list[units.Unit]) -> dict[str, str]:
    """dir -> the point (`owner:point`) that takes files from it; a dir used twice is an error."""
    out: dict[str, str] = {}
    for u in members:
        for p, spec in u.points.items():
            d = spec.get("dir")
            if d:
                if d in out:
                    raise EchoError(f"dir {d!r} is taken by both {out[d]} and {u.name}:{p}")
                out[d] = f"{u.name}:{p}"
    return out


def dirs_for(unit: units.Unit, available: dict[str, units.Unit]) -> set[str]:
    """The data-point dirs `unit` may have: its own points' and those of the units it requires."""
    owners = [unit] + [available[n] for n in unit.requires if n in available]
    return {spec["dir"] for u in owners for spec in u.points.values() if spec.get("dir")}


def check(members: list[units.Unit]) -> None:
    """The set as a whole: contracts, contribution targets, ids, dirs, order (spec/points.md)."""
    by = {u.name: u for u in members}
    problems: list[str] = []
    if "core" not in by:
        problems.append("no core in the set")
    for u in members:
        for n, least in u.requires.items():
            if n not in by:
                problems.append(f"{u.name} requires {n}, not in the set")
            elif by[n].contract < least:
                problems.append(f"{u.name} requires {n} >={least}, the set has {by[n].contract}")
        for target, items in u.contrib.items():
            owner, _, point = target.partition(":")
            if owner != u.name and owner not in u.requires and owner != "core" and u.name != "local":
                problems.append(f"{u.name} contributes to {target} without requiring {owner}")
            if owner in by and point not in by[owner].points:
                problems.append(f"{u.name} contributes to {target}: no such point")
            spec = by[owner].points.get(point) if owner in by else None
            if spec:
                for c in items:
                    if spec["mode"] == "data" and "value" not in c:
                        problems.append(f"{u.name}:{c['id']}: {target} is a data point: give a value")
                    if spec["mode"] != "data" and "run" not in c:
                        problems.append(f"{u.name}:{c['id']}: {target} is a {spec['mode']} point: give run")
                    if spec["mode"] == "data" and "schema" in spec and "value" in c:
                        problems += [f"{u.name}:{c['id']}: {e}" for e in schema.errors(c["value"], spec["schema"])]
        if u.name == "local":
            for key in u.data.get("configure", {}):
                if key not in by:
                    problems.append(f"local configures {key}, not in the set")
    ids: dict[str, str] = {}
    for u in members:
        for target, items in u.contrib.items():
            for c in items:
                cid = f"{u.name}:{c['id']}"
                if cid in ids:
                    problems.append(f"contribution id {cid} is used twice ({ids[cid]}, {target})")
                ids[cid] = target
    try:
        point_dirs(members)
    except EchoError as e:
        problems.append(str(e))
    if problems:
        raise EchoError("the set does not hold together:\n  " + "\n  ".join(problems))
    for u in members:
        for target in u.contrib:
            contributions(members, target)  # raises on unknown after/before and cycles


def contributions(members: list[units.Unit], target: str) -> list[tuple[str, units.Unit, dict]]:
    """(id, unit, contribution) of every contribution to `target`, in order: units in set order, then after/before,
    equal ones by id (spec/points.md)."""
    rank = {u.name: i for i, u in enumerate(members)}
    found = [(f"{u.name}:{c['id']}", u, c) for u in members for c in u.contrib.get(target, [])]
    ids = {cid for cid, _, _ in found}
    after: dict[str, set[str]] = {cid: set() for cid in ids}
    for cid, _, c in found:
        for other in c.get("after", []):
            if other in ids:
                after[cid].add(other)
            else:
                raise EchoError(f"{cid}: after {other}: no such contribution to {target}")
        for other in c.get("before", []):
            if other in ids:
                after[other].add(cid)
            else:
                raise EchoError(f"{cid}: before {other}: no such contribution to {target}")
    # units' order is a soft order: explicit after/before wins over it
    by_id = {cid: (u, c) for cid, u, c in found}
    out: list[str] = []
    pending = set(ids)
    while pending:
        ready = [cid for cid in pending if after[cid] <= set(out)]
        if not ready:
            raise EchoError(f"contributions to {target} order in a cycle: {', '.join(sorted(pending))}")
        ready.sort(key=lambda cid: (rank[by_id[cid][0].name], cid))
        out.append(ready[0])
        pending.discard(ready[0])
    return [(cid, by_id[cid][0], by_id[cid][1]) for cid in out]


def entry(unit: units.Unit, origin: str) -> dict:
    return {"from": origin, "api": unit.contract, "hash": unit.hash}


def document(members: list[units.Unit]) -> dict:
    core = next(u for u in members if u.name == "core")
    return {"set": 1, "core": entry(core, core.origin),
            "units": {u.name: entry(u, u.origin) for u in members if u.name not in ("core", "local")}}


def set_hash(doc: dict) -> str:
    return build.sha(build.canonical({"core": doc["core"], "units": doc["units"]}))


def write(doc: dict, root: Path) -> Path:
    """The set document into `<root>/sets/<hash>.json` (a store layout); returns its path."""
    errs = schema.errors(doc, schema.load_spec("set"))
    if errs:
        raise EchoError("set document is not valid:\n  " + "\n  ".join(errs))
    path = root / "sets" / f"{set_hash(doc)}.json"
    if path.exists():
        return path
    data = (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode("utf-8")
    try:
        stores.write_atomic(path, data)
    except PermissionError:
        # Another process may have put the same set in place first: Windows refuses the replace of an existing
        # file then (WinError 32); a set already holding our document is the one we meant to write.
        try:
            same = path.read_bytes() == data
        except OSError:
            same = False
        if not same:
            raise
    return path


def read(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise EchoError(f"no set {path}")
    except ValueError as e:
        raise EchoError(f"{path}: {e}")
    errs = schema.errors(doc, schema.load_spec("set"))
    if errs:
        raise EchoError(f"{path}: not a set:\n  " + "\n  ".join(errs))
    return doc
