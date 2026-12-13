"""Import of an echo 1 project (`import`, run once by `echo-install import`): every core:import contribution takes
its unit's data and settings out of the old `_echo/`; core merges what they return into local's unit.json, puts the
clone's and machine's stores back when one fails, and says what of the old `_echo/` nobody carried."""
import json
import sqlite3
from pathlib import Path

from . import schema, stores
from .api import Api
from .errors import EchoError
from .host import remove_tree
from .stores import write_atomic

# echo 1's own machinery: echo 2 replaces it, nothing of it is a project's data
MACHINERY = ("echo.py", "echo_lib", "VERSION", "bundles", "bundles.json", "migrations", "migrated", "base.json",
             "index.md", "triggers.txt", ".gitignore", ".gitattributes")  # what echo 1 itself wrote
CONFIG = "config.json"
TRIGGERS = "triggers.txt"


def installed(v1: Path) -> dict:
    """What echo 1's bundles put into the project (`bundles.json`): files (path under `_echo/` -> the hash of what
    was installed), areas, tags, skill bindings (`name area tag`), trigger lines, and what they wrote outside `_echo/`:
    the agents' hooks (`EVENT 'matcher' 'args'`) and the lines in CLAUDE.md / AGENTS.md (links)."""
    p = v1 / "bundles.json"
    out = {"files": {}, "areas": [], "tags": [], "skills": [], "triggers": [], "hooks": [], "links": []}
    if not p.is_file():
        return out
    try:
        record = json.loads(p.read_text(encoding="utf-8-sig"))
        items = [k for b in record.values() for k in b["items"].items()]
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise EchoError(f"{p}: not echo 1's record of installed bundles ({e})")
    kinds = {"area": "areas", "tag": "tags", "skill": "skills", "trigger": "triggers"}
    for key, value in items:
        kind, _, what = key.partition(":")
        if kind == "file":
            out["files"][what] = value
        elif kind == "hook":
            out["hooks"].append(f"{what} {value}".removesuffix(" present"))
        elif kind == "link":
            out["links"].append(what)
        elif kind in kinds:
            out[kinds[kind]].append(" ".join(what.split()) if kind in ("skill", "trigger") else what)
    return out


def file_hash(path: Path) -> str:
    """echo 1's hash of an installed file (`bundles.json`)."""
    import hashlib
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16]


def run(rt, v1: Path) -> int:
    if not (v1 / "echo.py").is_file():
        raise EchoError(f"{v1}: not an echo 1 _echo/ (no echo.py)")
    mark = rt.common_dir / "echo" / "imported"
    if mark.exists():
        raise EchoError(f"this clone imported echo 1 already ({mark.read_text(encoding='utf-8').strip()})")
    local = rt.root / "_echo" / "local" / "unit.json"
    doc = json.loads(local.read_text(encoding="utf-8"))
    inst = installed(v1)
    shared = _shared_stores(rt)
    before = {p for p in shared if p.exists()}
    took: list[str] = []
    try:
        for cid, result in Api(rt, "core").point("core:import").call(
                {"v1": str(v1), "common": str(rt.common_dir), "installed": inst}):
            unit, result = cid.split(":", 1)[0], result or {}
            for target, settings in result.get("configure", {}).items():
                _configurable(rt, unit, target)
                _merge(doc.setdefault("configure", {}).setdefault(target, {}), settings, f"{target}'s settings", unit)
            for target, items in result.get("contrib", {}).items():
                doc.setdefault("contrib", {}).setdefault(target, []).extend(items)
            for cid in result.get("disable", []):
                if cid not in doc.setdefault("disable", []):
                    doc["disable"].append(cid)
            took += result.get("took", [])
            for note in result.get("notes", []):
                print(f"{unit}: {note}")
        _valid(rt, doc)
    except BaseException:
        for p in shared:
            if p not in before:
                remove_tree(p)
        raise
    write_atomic(local, (json.dumps(doc, indent=2) + "\n").encode())
    for note in left(v1, inst, took):
        print(f"not carried: {note}")
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(str(v1) + "\n", encoding="utf-8")
    return 0


def _merge(into: dict, new: dict, where: str, unit: str) -> None:
    """Settings two importers give add up key by key (objects merged); the same key given two values is refused."""
    for k, v in new.items():
        if isinstance(v, dict) and isinstance(into.get(k), dict):
            _merge(into[k], v, f"{where}.{k}", unit)
        elif k in into and into[k] != v:
            raise EchoError(f"{unit}'s import sets {where}.{k} to {v!r}, already {into[k]!r}")
        else:
            into[k] = v


def _shared_stores(rt) -> list[Path]:
    """The clone's and the machine's stores of the set: an import that fails takes back the ones it made (the git
    ones go with the new `_echo/`)."""
    return [stores.location(s["scope"], u.name, name, rt.root, rt.common_dir, rt.home)
            for u in rt.members for name, s in u.stores.items() if s["scope"] in ("clone", "machine")]


def _configurable(rt, unit: str, target: str) -> None:
    seen, todo = set(), [unit]
    while todo:
        n = todo.pop()
        if n not in seen:
            seen.add(n)
            todo += list(rt.by[n].requires)
    if target not in seen:
        raise EchoError(f"{unit}'s import configures {target}, which it does not require")


def _valid(rt, doc: dict) -> None:
    """The settings and contributions the importers gave, as `check` will judge them."""
    problems = []
    for name, value in doc.get("configure", {}).items():
        sch = rt.by[name].data.get("settings", {}).get("schema", {"type": "object"})
        props = sch.get("properties", {})
        full = {k: v["default"] for k, v in props.items() if isinstance(v, dict) and "default" in v} | value
        problems += [f"settings of {name}: unknown {k}" for k in sorted(set(full) - set(props))]
        problems += [f"settings of {name}: {e}" for e in schema.errors(full, sch)]
    ids = set()
    for target, items in doc.get("contrib", {}).items():
        owner, _, point = target.partition(":")
        spec = rt.by[owner].points.get(point) if owner in rt.by else None
        if spec is None:
            problems.append(f"local contributes to {target}: no such point")
            continue
        if owner != "core" and owner not in doc.get("requires", {}):
            problems.append(f"local contributes to {target} without requiring {owner}")
        for c in items:
            if c["id"] in ids:
                problems.append(f"local:{c['id']} is given twice")
            ids.add(c["id"])
            if spec["mode"] == "data" and "schema" in spec:
                problems += [f"local:{c['id']}: {e}" for e in schema.errors(c.get("value"), spec["schema"])]
    known = rt.contribution_ids() | rt.file_ids()
    problems += [f"local disables {cid}: no such contribution or file" for cid in doc.get("disable", [])
                 if cid not in known]
    if problems:
        raise EchoError("the import gives a local unit that does not hold together:\n  " + "\n  ".join(problems))


def left(v1: Path, inst: dict, took: list[str]) -> list[str]:
    """What of the old `_echo/` no importer carried: its files (but echo 1's machinery and the unchanged files
    bundles installed), its trigger lines and its config keys; `took` holds paths (a folder: all under it), `config.json:<key>` and
    `triggers.txt:<line>`."""
    taken = {t.rstrip("/") for t in took}

    def is_taken(rel: str) -> bool:
        parts = rel.split("/")
        return any("/".join(parts[:i]) in taken for i in range(1, len(parts) + 1))

    out = []
    for p in sorted(v1.rglob("*")):
        rel = p.relative_to(v1).as_posix()
        if not p.is_file() or "__pycache__" in p.parts or rel.split("/")[0] in MACHINERY or rel == CONFIG:
            continue
        if is_taken(rel):
            continue
        if rel in inst["files"]:
            if file_hash(p) != inst["files"][rel]:
                out.append(f"{rel} (a bundle's file, changed in the project)")
            continue
        out.append(rel)
    triggers = v1 / TRIGGERS
    if triggers.is_file():
        known = set(inst["triggers"]) | {" ".join(t[len(TRIGGERS) + 1:].split()) for t in taken
                                          if t.startswith(TRIGGERS + ":")}
        out += [f"triggers.txt: {line}" for line in (" ".join(l.split()) for l in
                triggers.read_text(encoding="utf-8-sig").splitlines()) if line and line not in known]
    cfg = v1 / CONFIG
    if cfg.is_file():
        try:
            keys = json.loads(cfg.read_text(encoding="utf-8-sig"))
        except ValueError as e:
            raise EchoError(f"{cfg}: {e}")
        out += [f"config.json: {k}" for k in keys if f"{CONFIG}:{k}" not in taken]
    return out


# the helpers an importer gets through `api` -----------------------------------------------------------------------

def config(v1: Path) -> dict:
    """echo 1's `config.json` ({} when there is none)."""
    p = v1 / CONFIG
    if not p.is_file():
        return {}
    try:
        cfg = json.loads(p.read_text(encoding="utf-8-sig"))
    except ValueError as e:
        raise EchoError(f"{p}: {e}")
    if not isinstance(cfg, dict):
        raise EchoError(f"{p}: not an object")
    return cfg


def tables(src: Path, db: sqlite3.Connection, drop: tuple[str, ...] = ()) -> dict[str, int]:
    """Every row of every table of the echo 1 sqlite database `src` into `db` (whose schema the unit made, its tables
    empty), by column name, ids kept; read as one consistent view (its write-ahead log included). A table or column
    `db` lacks is refused unless the table is in `drop` (then it is left out); a column only `db` has gets its
    default. Rows copied per table, and `-<table>` for the dropped ones that held rows."""
    if not src.is_file():
        return {}
    mem = sqlite3.connect(":memory:")
    try:
        s = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True)
        try:
            s.backup(mem)
        finally:
            s.close()
        have = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        out, copy = {}, []
        for (t,) in mem.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
            n = mem.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            if t not in have:
                if t not in drop:
                    raise EchoError(f"{src}: table {t} has no place in echo 2's database")
                if n:
                    out[f"-{t}"] = n
                continue
            cols = [r[1] for r in mem.execute(f'PRAGMA table_info("{t}")')]
            missing = sorted(set(cols) - {r[1] for r in db.execute(f'PRAGMA table_info("{t}")')})
            if missing:
                raise EchoError(f"{src}: {t}.{', '.join(missing)} has no place in echo 2's database")
            if db.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]:
                raise EchoError(f"{t} holds rows already: echo 1 is imported into an empty database only")
            copy.append((t, cols))
            out[t] = n
        with db:  # one transaction: all of it or nothing
            for t, cols in copy:
                names = ", ".join(f'"{c}"' for c in cols)
                db.executemany(f'INSERT INTO "{t}" ({names}) VALUES ({", ".join("?" * len(cols))})',
                               mem.execute(f'SELECT {names} FROM "{t}"'))
        return out
    except sqlite3.Error as e:
        raise EchoError(f"{src}: {e}")
    finally:
        mem.close()
