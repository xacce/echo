"""Bundles: knowledge, scripts and trigger bindings that echo ships and a project installs.

Source: `bundles/<name>/bundle.json` plus `bundles/<name>/files/{checks,scripts,knowledge}/...`, copied as is
into `_echo/` (`files/skills/<skill>/` makes catalog skills; `skills` in bundle.json binds them). After install the content is ordinary project content. `_echo/bundles.json` remembers what each
installed bundle delivered (version and items), so it can be upgraded or removed later without touching what
the project changed: such items are conflicts, and the user decides (`keep` the project's, or `take` the bundle's).
"""
import hashlib
import json
import shlex
from dataclasses import dataclass
from pathlib import Path

from . import changes, index, skills, triggers
from .base import build
from .errors import EchoError, check_name, has_cyrillic
from .gitinfo import head_sha_or_none as head_sha
from .history import append_event
from .knowledge import knowledge_files, parse_md
from .project import ALL, write_text
from .validate import TAG_LIMIT

DEST_DIRS = ("checks", "scripts", "knowledge", "skills")
KIND_ORDER = ("area", "tag", "file", "skill", "trigger")
MODES = ("keep", "take")


class BundleConflict(EchoError):
    pass


@dataclass
class Bundle:
    name: str
    version: str
    description: str
    includes: list[str]
    areas: dict[str, str]
    tags: dict[str, str]
    bindings: list[triggers.Binding]
    skills: list[skills.Binding]
    files: dict[str, Path]  # path under _echo/ -> source file


def source_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "bundles"


def _load_one(d: Path) -> Bundle:
    meta = json.loads((d / "bundle.json").read_text(encoding="utf-8-sig"))
    fd = d / "files"
    files = {p.relative_to(fd).as_posix(): p for p in sorted(fd.rglob("*"))
             if p.is_file() and "__pycache__" not in p.parts} if fd.exists() else {}
    return Bundle(
        name=meta["name"], version=str(meta["version"]), description=meta.get("description", ""),
        includes=list(meta.get("includes", [])), areas=dict(meta.get("areas", {})), tags=dict(meta.get("tags", {})),
        bindings=[triggers.Binding(t[0], t[1], tuple(t[2:])) for t in meta.get("triggers", [])], files=files,
        skills=[skills.Binding(*s) for s in meta.get("skills", [])],
    )


def catalog(src: Path) -> dict[str, Bundle]:
    out = {}
    if src.exists():
        for d in sorted(src.iterdir()):
            if (d / "bundle.json").exists():
                try:
                    out[d.name] = _load_one(d)
                except (ValueError, KeyError, IndexError, TypeError) as e:
                    raise EchoError(f"bundles/{d.name}/bundle.json: {type(e).__name__}: {e}")
    return out


def closure(cat: dict[str, Bundle], name: str) -> list[str]:
    """`name` and everything it includes, dependencies first."""
    order: list[str] = []

    def visit(n: str, stack: tuple[str, ...]) -> None:
        if n in stack:
            raise EchoError(f"bundle include cycle: {' -> '.join(stack + (n,))}")
        if n not in cat:
            raise EchoError(f"unknown bundle {n!r}")
        for inc in cat[n].includes:
            visit(inc, stack + (n,))
        if n not in order:
            order.append(n)

    visit(name, ())
    return order


def validate(src: Path) -> list[str]:
    try:
        cat = catalog(src)
    except EchoError as e:
        return [str(e)]
    errs = []
    for dname, b in cat.items():
        w = f"bundles/{dname}"
        if b.name != dname:
            errs.append(f"{w}: name {b.name!r} differs from the folder name")
        if not b.version or not b.description:
            errs.append(f"{w}: version and description are required")
        try:
            names = closure(cat, dname)
        except EchoError as e:
            errs.append(f"{w}: {e}")
            names = [dname]
        tags = {t for n in names for t in cat[n].tags}
        files = {f for n in names for f in cat[n].files}
        for kind, d in (("area", b.areas), ("tag", b.tags)):
            for n, desc in d.items():
                try:
                    check_name(n, kind)
                    changes.check_description(desc)
                except EchoError as e:
                    errs.append(f"{w}: {kind} {n}: {e}")
        for rel, p in b.files.items():
            if rel.split("/")[0] not in DEST_DIRS or "/" not in rel:
                errs.append(f"{w}: files/{rel}: must be under one of {', '.join(DEST_DIRS)}")
            elif rel.startswith("knowledge/"):
                errs += _check_knowledge(f"{w}/files/{rel}", p, tags)
        skills = {rel.split("/")[1] for rel in b.files if rel.startswith("skills/") and rel.count("/") >= 2}
        for skill in sorted(skills):
            if f"skills/{skill}/SKILL.md" not in b.files:
                errs.append(f"{w}: files/skills/{skill}: no SKILL.md")
        for sb in b.skills:
            if f"skills/{sb.skill}/SKILL.md" not in files:
                errs.append(f"{w}: skill {sb.skill!r} is not delivered by the bundle or its includes")
            if sb.tag != ALL and sb.tag not in tags:
                errs.append(f"{w}: skill {sb.skill}: tag {sb.tag!r} is not declared by the bundle or its includes")
            if sb.area != ALL and sb.area not in {a for n in names for a in cat[n].areas}:
                errs.append(f"{w}: skill {sb.skill}: area {sb.area!r} is not declared by the bundle or its includes")
            if sb.area == ALL and sb.tag == ALL:
                errs.append(f"{w}: skill {sb.skill}: bind it to an area, a tag or both")
        for bd in b.bindings:
            try:
                triggers.check_trigger(bd.trigger)
            except EchoError as e:
                errs.append(f"{w}: {e}")
            if bd.script not in files:
                errs.append(f"{w}: trigger script {bd.script!r} is not delivered by the bundle or its includes")
    return errs


def _check_knowledge(where: str, path: Path, tags: set[str]) -> list[str]:
    kf = parse_md(path)
    errs = []
    if kf.area != ALL or kf.common:
        errs.append(f"{where}: bundle knowledge must be area {ALL!r} with tag sections only")
    for s in kf.sections:
        if s.tag not in tags:
            errs.append(f"{where}:{s.line}: tag {s.tag!r} is not declared by the bundle or its includes")
        if len(s.text) > TAG_LIMIT:
            errs.append(f"{where}:{s.line}: tag {s.tag!r}: {len(s.text)} > {TAG_LIMIT} chars")
    if any(has_cyrillic(l) for l in kf.lines):
        errs.append(f"{where}: cyrillic is not allowed")
    return errs


# --- items: what a bundle delivers, keyed `kind:name` ---------------------------------------------------------

def _hash(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()[:16]


def desired(b: Bundle) -> dict[str, str]:
    items = {f"area:{n}": d for n, d in b.areas.items()}
    items.update({f"tag:{n}": d for n, d in b.tags.items()})
    items.update({f"file:{rel}": _hash(p.read_bytes()) for rel, p in b.files.items()})
    items.update({f"skill:{sb.line()}": "bound" for sb in b.skills})
    items.update({f"trigger:{bd.line()}": "bound" for bd in b.bindings})
    return items


def _binding(line: str) -> triggers.Binding:
    parts = shlex.split(line)
    return triggers.Binding(parts[0], parts[1], tuple(parts[2:]))


def current(project, key: str) -> str | None:
    kind, _, rest = key.partition(":")
    if kind in ("area", "tag"):
        d = project.areas() if kind == "area" else project.tags()
        return d.description(rest) if d.is_active(rest) else None
    if kind == "file":
        p = project.echo_dir / rest
        return _hash(p.read_bytes()) if p.exists() else None
    if kind == "skill":
        return "bound" if skills.parse_line(rest) in skills.load(project) else None
    return "bound" if _binding(rest) in triggers.load(project) else None


def _in_use(project, tag: str) -> list[str]:
    return [p.relative_to(project.root).as_posix() for p in knowledge_files(project)
            if any(s.tag == tag for s in parse_md(p).sections)]


def _apply(project, b: Bundle | None, key: str, want: str | None, notes: list[str]) -> None:
    kind, _, rest = key.partition(":")
    ref = f"bundle:{b.name if b else '?'}"
    if kind in ("area", "tag"):
        d = project.areas() if kind == "area" else project.tags()
        if want is None:
            used = _in_use(project, rest) if kind == "tag" else []
            if used:
                notes.append(f"kept tag {rest!r}: project knowledge still uses it ({', '.join(used)})")
            elif d.is_active(rest):
                getattr(changes, f"{kind}_remove")(project, rest, ref=ref)
        elif d.is_active(rest):
            changes.describe(project, kind, rest, want, ref=ref)
        else:
            getattr(changes, f"{kind}_add")(project, rest, want, ref=ref)
    elif kind == "file":
        p = project.echo_dir / rest
        if want is None:
            p.unlink(missing_ok=True)
            if rest.startswith("skills/"):
                _prune(p.parent, skills.skills_dir(project))
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b.files[rest].read_bytes())
    elif kind == "skill":
        (skills.bind if want else skills.unbind)(project, skills.parse_line(rest))
    elif want is None:
        triggers.remove(project, _binding(rest))
    else:
        triggers.add(project, _binding(rest))


def _prune(d: Path, stop: Path) -> None:
    """Removes `d` and its parents up to `stop` (excluded) while they are empty."""
    while d != stop and d.is_dir() and not any(d.iterdir()):
        d.rmdir()
        d = d.parent


def _sorted_ops(ops: list[tuple[str, str | None]]) -> list[tuple[str, str | None]]:
    kind = lambda key: KIND_ORDER.index(key.split(":", 1)[0])  # noqa: E731
    removals = sorted((o for o in ops if o[1] is None), key=lambda o: -kind(o[0]))
    adds = sorted((o for o in ops if o[1] is not None), key=lambda o: kind(o[0]))
    return removals + adds


def _describe_conflict(name: str, key: str, old, cur, want) -> str:
    show = lambda v: "absent" if v is None else (v if not key.startswith(("file:", "trigger:")) else "present")  # noqa: E731
    if key.startswith("file:") and cur is not None and want is not None:
        return f"  {key}: changed in the project; bundle {name} has another version"
    return f"  {key}: project has {show(cur)!s}, bundle {name} wants {show(want)!s} (it delivered {show(old)!s})"


# --- operations ---------------------------------------------------------------------------------------------

def load_record(project) -> dict:
    if not project.bundles_path.exists():
        return {}
    return json.loads(project.bundles_path.read_text(encoding="utf-8"))


def _save_record(project, rec: dict) -> None:
    write_text(project.bundles_path, json.dumps(rec, ensure_ascii=False, indent=1, sort_keys=True) + "\n")


def _sync(project, name: str, b: Bundle | None, mode: str | None) -> list[str]:
    """Brings the project to bundle `b` (None = remove `name`). Returns notes; raises BundleConflict."""
    if mode not in (None, *MODES):
        raise EchoError(f"mode must be one of {MODES}")
    rec = load_record(project)
    old_items = rec.get(name, {}).get("items", {})
    new_items = desired(b) if b else {}
    others = {k for n, r in rec.items() if n != name for k in r["items"]}
    ops, conflicts = [], []
    for key in sorted(set(old_items) | set(new_items)):
        old, want, cur = old_items.get(key), new_items.get(key), current(project, key)
        if (want is None and key in others) or cur == want:
            continue
        if cur == old:
            ops.append((key, want))
        else:
            conflicts.append((key, old, cur, want))
    if conflicts and mode is None:
        lines = [_describe_conflict(name, *c) for c in conflicts]
        raise BundleConflict(f"bundle {name}: the project changed what the bundle delivered; nothing was changed.\n"
                             + "\n".join(lines) + "\nShow this to the user; rerun with --keep (keep the project's "
                             "versions) or --take (take the bundle's).")
    if mode == "take":
        ops += [(key, want) for key, _, _, want in conflicts]
    notes = [f"kept the project's {key}" for key, *_ in conflicts] if mode == "keep" else []
    for key, want in _sorted_ops(ops):
        _apply(project, b, key, want, notes)
    rec = load_record(project)
    if b is None:
        rec.pop(name, None)
    else:
        rec[name] = {"version": b.version, "includes": b.includes, "items": new_items}
    _save_record(project, rec)
    return notes


def _finish(project) -> None:
    build(project)
    index.write(project)
    triggers.install_hooks(project)


def install(project, src: Path, name: str, mode: str | None = None) -> list[str]:
    cat = catalog(src)
    rec = load_record(project)
    out = []
    for n in closure(cat, name):
        if n in rec:
            continue
        out += _sync(project, n, cat[n], mode)
        append_event(project, "bundle_installed", head_sha(project.root), name=n, version=cat[n].version)
        out.append(f"installed {n} {cat[n].version}")
    _finish(project)
    return out or [f"{name} is already installed"]


def upgrade(project, src: Path, names: list[str] | None = None, mode: str | None = None) -> list[str]:
    cat = catalog(src)
    rec = load_record(project)
    wanted = names or sorted(rec)
    order = [n for w in wanted for n in closure(cat, w)]
    out = []
    for n in dict.fromkeys(order):
        if n not in rec:
            out += _sync(project, n, cat[n], mode)
            out.append(f"installed {n} {cat[n].version}")
        elif rec[n]["version"] != cat[n].version:
            out += _sync(project, n, cat[n], mode)
            append_event(project, "bundle_upgraded", head_sha(project.root), name=n,
                         old=rec[n]["version"], new=cat[n].version)
            out.append(f"upgraded {n} {rec[n]['version']} -> {cat[n].version}")
        elif rec[n]["items"] != desired(cat[n]):  # the source changed without a new version (echo development)
            out += _sync(project, n, cat[n], mode)
            out.append(f"updated {n} {cat[n].version} (same version)")
    _finish(project)
    return out or ["everything is up to date"]


def remove(project, name: str, mode: str | None = None) -> list[str]:
    rec = load_record(project)
    if name not in rec:
        raise EchoError(f"bundle {name!r} is not installed")
    users = [n for n, r in rec.items() if name in r.get("includes", [])]
    if users:
        raise EchoError(f"bundle {name!r} is included by {', '.join(users)}; remove those first")
    out = _sync(project, name, None, mode)
    append_event(project, "bundle_removed", head_sha(project.root), name=name, version=rec[name]["version"])
    _finish(project)
    return out + [f"removed {name}"] + [f"{inc} stays installed" for inc in rec[name].get("includes", [])]


def status(project, src: Path) -> list[str]:
    cat = catalog(src)
    rec = load_record(project)
    out = []
    for n in sorted(set(cat) | set(rec)):
        have = rec.get(n, {}).get("version")
        avail = cat[n].version if n in cat else None
        state = "not installed" if have is None else ("installed" if have == avail else f"installed {have}")
        desc = cat[n].description if n in cat else "(no longer in the source)"
        out.append(f"{n} {avail or '-'}  {state}  {desc}")
    return out
