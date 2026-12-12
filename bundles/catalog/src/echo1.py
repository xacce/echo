"""core:import of catalog: the project's own areas, tags, knowledge, catalog skills and their bindings go into the
local unit (`_echo/local/`); hints and requests, usage hits and search keys into catalog's stores. What echo 1's
bundles installed (`installed`) is not carried: the units give their own now. echo 1's journal of changes
(`history/`) is not carried: git holds the changes."""
import json
import re
from pathlib import Path

from . import dictionary, files, knowledge
from .local import local_dir
from .search import ANY_DIR, COMMON

LOCAL_MARK = "[local]"  # echo 1 marked a line of echo's own source repo that was a fact about that repo alone
RECORD_KINDS = ("hint", "area", "tag")
RECORD_STATUSES = ("open", "applied", "rejected")


def take(api, payload: dict) -> dict:
    v1, inst = Path(payload["v1"]), payload["installed"]
    local = local_dir(api)
    took, notes, disable = [], [], []
    for kind in ("area", "tag"):
        got, gone = _dictionary(api, v1, kind)
        given = {fid.split("/", 1)[1][:-len(".json")]: fid for fid, _ in api.point(f"catalog:{dictionary.DIRS[kind]}").files()}
        for name, desc in sorted(got.items()):
            if name in inst[dictionary.DIRS[kind]] or name in given:
                continue
            bad = dictionary.name_problem(name, kind) or dictionary.description_problem(desc)
            if bad:
                raise api.EchoError(f"{kind} {name!r} of echo 1: {bad}")
            files.write(local / dictionary.DIRS[kind] / f"{name}.json", json.dumps({"description": desc}) + "\n")
        disable += [given[n] for n in sorted(gone) if n in given]  # removed in the project: stays removed
        took += [dictionary.DIRS[kind], f"{dictionary.DIRS[kind]}.txt"]
    took += _knowledge(api, v1, inst, local)
    contrib, t = _bindings(api, v1, inst)
    took += t + _skills(api, v1, inst, local)
    counts = {"records": _records(api, v1), "hits": _hits(api, v1), "keys": _keys(api, v1)}
    took += ["hints", "hits", "hits.jsonl", "search"]
    history = len(list((v1 / "history").glob("*.json"))) + (
        len((v1 / "history.jsonl").read_text(encoding="utf-8").splitlines()) if (v1 / "history.jsonl").is_file() else 0)
    if history:
        notes.append(f"{history} events of echo 1's history not carried: git log holds the changes")
    took += ["history", "history.jsonl"]
    configure = {}
    ignore = v1 / "migrate-ignore.txt"
    if ignore.is_file():
        configure["nested_ignore"] = [l.strip() for l in ignore.read_text(encoding="utf-8-sig").splitlines()
                                      if l.strip() and not l.strip().startswith("#")]
        took.append("migrate-ignore.txt")
    counts |= {"bindings": len(contrib), "removed areas and tags disabled": len(disable)}
    if any(counts.values()):
        notes.append(", ".join(f"{n} {k}" for k, n in counts.items() if n))
    return {"configure": {"catalog": configure} if configure else {},
            "contrib": {"catalog:bindings": contrib} if contrib else {}, "disable": disable, "took": took,
            "notes": notes}


def _dictionary(api, v1: Path, kind: str) -> tuple[dict[str, str], set[str]]:
    """echo 1's areas or tags: the old single file (`areas.txt`: `name description`, `!name` removed) under the
    files (`areas/<name>.json`: `{"description"}` or `{"removed": true}`)."""
    got, gone = {}, set()
    legacy = v1 / f"{dictionary.DIRS[kind]}.txt"
    if legacy.is_file():
        for line in legacy.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line.startswith("!"):
                name = line[1:].split()[0]
                got.pop(name, None)
                gone.add(name)
            elif line:
                name, *desc = line.split(None, 1)
                gone.discard(name)
                got[name] = " ".join(desc[0].split()) if desc else ""
    for p in sorted((v1 / dictionary.DIRS[kind]).glob("*.json")):
        try:
            rec = json.loads(p.read_text(encoding="utf-8-sig"))
        except ValueError as e:
            raise api.EchoError(f"{p}: {e}")
        if not isinstance(rec, dict) or not (rec.get("removed") is True or isinstance(rec.get("description"), str)):
            raise api.EchoError(f"{p}: neither {{\"description\": ...}} nor {{\"removed\": true}}")
        if rec.get("removed"):
            got.pop(p.stem, None)
            gone.add(p.stem)
        else:
            gone.discard(p.stem)
            got[p.stem] = " ".join(rec["description"].split())
    return got, gone


def unmark(text: str) -> str:
    out = []
    for line in text.split("\n"):
        if line.lstrip().startswith(LOCAL_MARK):
            rest = line.lstrip()[len(LOCAL_MARK):]
            line = rest[1:] if rest.startswith(" ") else rest
        out.append(line)
    return "\n".join(out)


def _knowledge(api, v1: Path, inst: dict, local: Path) -> list[str]:
    took = []
    for p in sorted((v1 / "knowledge").rglob("*")):
        rel = p.relative_to(v1).as_posix()
        if not p.is_file() or rel in inst["files"] or "__pycache__" in p.parts:
            continue
        if p.suffix != ".md":
            raise api.EchoError(f"{rel}: echo 1 knowledge is .md files only")
        text = unmark(knowledge.read(p))
        if not text.split("\n", 1)[0].lstrip("#").strip():
            raise api.EchoError(f"{rel}: the first line names no area")
        files.write(local / rel, text)
        took.append(rel)
    return took


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", ("any" if s == dictionary.ALL else s).lower()).strip("-") or "x"


def _bindings(api, v1: Path, inst: dict) -> tuple[list[dict], list[str]]:
    """echo 1's catalog skill bindings (`bindings/*.txt`, `NAME AREA TAG`; under them the old `skills.txt`) the
    project made: local's catalog:bindings."""
    lines = []
    legacy = v1 / "skills.txt"
    if legacy.is_file():
        lines += [" ".join(l.split()) for l in legacy.read_text(encoding="utf-8-sig").splitlines()
                  if l.strip() and not l.strip().startswith("#")]
    lines += [" ".join(p.read_text(encoding="utf-8-sig").split()) for p in sorted((v1 / "bindings").glob("*.txt"))]
    given = [(v["skill"], v["area"], v["tag"]) for _, v in api.point("catalog:bindings").values()]
    out, ids = [], set()
    for line in sorted(dict.fromkeys(l for l in lines if l)):
        parts = line.split()
        if len(parts) != 3:
            raise api.EchoError(f"catalog skill binding {line!r} of echo 1: not `NAME AREA TAG`")
        if line in inst["skills"] or tuple(parts) in given:
            continue
        cid = "binding-" + "-".join(_slug(x) for x in parts)
        base, n = cid[:60], 1
        while cid in ids:
            n += 1
            cid = f"{base}-{n}"
        ids.add(cid)
        out.append({"id": cid, "value": dict(zip(("skill", "area", "tag"), parts))})
    return out, ["bindings", "skills.txt"]


def _skills(api, v1: Path, inst: dict, local: Path) -> list[str]:
    """The project's own catalog skills (`skills/<name>/...` no bundle installed): local's `catalog-skills/`."""
    given = {fid.split("/", 2)[1] for fid, _ in api.point("catalog:skills").files()}
    took = []
    for p in sorted((v1 / "skills").rglob("*")):
        rel = p.relative_to(v1).as_posix()
        if not p.is_file() or rel in inst["files"] or "__pycache__" in p.parts:
            continue
        name = rel.split("/")[1]
        if name in given:
            continue
        files.write(local / "catalog-skills" / Path(rel).relative_to("skills"), p.read_bytes().decode("utf-8"))
        took.append(rel)
    return took


def _records(api, v1: Path) -> int:
    store, n = api.store("records"), 0
    for p in sorted((v1 / "hints").glob("*.json")):
        try:
            rec = json.loads(p.read_text(encoding="utf-8-sig"))
        except ValueError as e:
            raise api.EchoError(f"{p}: {e}")
        if (not isinstance(rec, dict) or rec.get("id") != p.stem or rec.get("kind") not in RECORD_KINDS
                or rec.get("status") not in RECORD_STATUSES or not isinstance(rec.get("text"), str)):
            raise api.EchoError(f"{p}: not an echo 1 hint or request (id, kind, status, text)")
        store.write(p.name, json.dumps(rec, ensure_ascii=False, indent=1) + "\n")
        n += 1
    return n


def _hits(api, v1: Path) -> int:
    """Usage hits, one file per branch (the old single `hits.jsonl` too, as it is)."""
    store, n = api.store("hits"), 0
    for p in [*sorted((v1 / "hits").glob("*.jsonl")), v1 / "hits.jsonl"]:
        if not p.is_file():
            continue
        lines = [l for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
        for i, line in enumerate(lines, 1):
            try:
                ok = isinstance(json.loads(line), dict)
            except ValueError:
                ok = False
            if not ok:
                raise api.EchoError(f"{p}:{i}: not a hit (a JSON object)")
        if lines:
            store.write(p.name, "\n".join(lines) + "\n")
            n += len(lines)
    return n


def _keys(api, v1: Path) -> int:
    """Search keys per section (`search/<area>/<tag>.json`; under them the old `search/keys.json`, by
    `area<TAB>tag`): they count while the section's text is the one they were written for."""
    found = {}
    legacy = v1 / "search" / "keys.json"
    if legacy.is_file():
        for sid, entry in json.loads(legacy.read_text(encoding="utf-8")).items():
            area, _, tag = sid.partition("\t")
            found[f"{ANY_DIR if area == dictionary.ALL else area}/{tag or COMMON}.json"] = entry
    for p in sorted((v1 / "search").glob("*/*.json")):
        try:
            found[f"{p.parent.name}/{p.name}"] = json.loads(p.read_text(encoding="utf-8"))
        except ValueError as e:
            raise api.EchoError(f"{p}: {e}")
    store = api.store("keys")
    for rel, entry in sorted(found.items()):
        if (not isinstance(entry, dict) or not isinstance(entry.get("hash"), str)
                or not isinstance(entry.get("keys"), list)):
            raise api.EchoError(f"search keys {rel} of echo 1: not {{\"hash\", \"keys\"}}")
        store.write(rel, json.dumps({"hash": entry["hash"], "keys": entry["keys"]}, ensure_ascii=False, indent=1,
                                    sort_keys=True) + "\n")
    return len(found)
