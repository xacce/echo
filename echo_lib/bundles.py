"""Bundles: knowledge, scripts and trigger bindings that echo ships and a project installs.

Source: `bundles/<name>/bundle.json` plus `bundles/<name>/files/{checks,scripts,knowledge,skills,claude-skills}/...`,
copied into `_echo/` (`files/skills/<skill>/` makes catalog skills, `skills` in bundle.json binds them;
`files/claude-skills/<skill>/`, `link` and `hooks` are placed for the agent by echo_lib/local.py). Knowledge and catalog
skills need the `catalog` bundle. Areas nest by dots; a bundle's areas can be mapped onto the project's
(`install --area FROM=TO`, FROM's children follow it): the area items, the first line of its knowledge files and its
skill bindings follow the mapping, kept in `_echo/bundles.json`. A bundle never makes the knowledge of an area and
a tag longer than the catalog allows: such an install or upgrade is refused before anything changes. After install the content is ordinary project content. `_echo/bundles.json` remembers what each
installed bundle delivered (version and items), so it can be upgraded or removed later without touching what
the project changed: such items are conflicts, and the user decides (`keep` the project's, or `take` the bundle's).
"""
import hashlib
import json
import re
import shlex
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import changes, local, triggers
from .errors import EchoError, check_name, has_cyrillic
from .gitinfo import head_sha_or_none as head_sha
from .history import append_event
from .project import ALL, parent, save_skill_lines, skill_lines, write_text

DEST_DIRS = ("checks", "scripts", "knowledge", "skills", "claude-skills")
KIND_ORDER = ("area", "tag", "file", "skill", "link", "hook", "trigger")
MODES = ("keep", "take")
CATALOG = "catalog"
BUNDLES_CHANGED = "echo:bundles-changed"
HEADER_RE = re.compile(r"^##\s+(\S+)\s*$")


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
    skills: list[str]  # `NAME AREA TAG` lines for _echo/skills.txt
    files: dict[str, Path]  # path under _echo/ -> source file
    link: str | None = None  # a line for CLAUDE.md / AGENTS.md
    hooks: list[list[str]] = field(default_factory=list)  # agent hooks: [EVENT, MATCHER, COMMAND]
    generated: list[str] = field(default_factory=list)  # files under _echo/ the bundle's scripts write
    requires: dict[str, str] = field(default_factory=dict)  # bundle -> the least version it can work with

    def area_names(self) -> set[str]:
        return set(self.areas) | {_knowledge_area(p.read_text(encoding="utf-8-sig"))
                                  for rel, p in self.files.items() if rel.startswith("knowledge/")} - {ALL}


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
        skills=[" ".join(s) for s in meta.get("skills", [])], link=meta.get("link"),
        generated=list(meta.get("generated", [])), hooks=[list(h) for h in meta.get("hooks", [])],
        requires={str(k): str(v) for k, v in meta.get("requires", {}).items()},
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


def _knowledge_area(text: str) -> str:
    return next((l.strip() for l in text.splitlines() if l.strip()), "")


def _sections(text: str) -> tuple[str, bool, set[str]]:
    """A knowledge file at a glance: its area, whether it has a common text, its tags. The format is the
    catalog's; the core reads only this much of it, to find collisions and tags in use."""
    lines = text.splitlines()
    first = next((i for i, l in enumerate(lines) if l.strip()), len(lines))
    tags, common = set(), False
    for line in lines[first + 1:]:
        m = HEADER_RE.match(line)
        if m:
            tags.add(m.group(1))
        elif line.strip() and not tags:
            common = True
    return (lines[first].strip() if first < len(lines) else ""), common, tags


def _catalog_lib(src: Path):
    """The knowledge parser and limits of the catalog bundle in `src`, or None without it. Knowledge is the
    catalog's format; the core uses the catalog's own code to check what bundles deliver."""
    scripts = src / CATALOG / "files" / "scripts"
    if not (scripts / "catalog_lib" / "limits.py").exists():
        return None
    if str(scripts) not in sys.path:
        sys.path.append(str(scripts))
    from catalog_lib import knowledge, limits
    return knowledge, limits


def validate(src: Path) -> list[str]:
    try:
        cat = catalog(src)
    except EchoError as e:
        return [str(e)]
    lib = _catalog_lib(src)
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
        areas = {a for n in names for a in cat[n].areas}
        files = {f for n in names for f in cat[n].files}
        needs_catalog = [rel for rel in b.files if rel.startswith(("knowledge/", "skills/"))] or b.skills
        if needs_catalog and CATALOG not in names:
            errs.append(f"{w}: delivers knowledge or catalog skills: include {CATALOG!r}")
        for kind, d in (("area", b.areas), ("tag", b.tags)):
            for n, desc in d.items():
                try:
                    check_name(n, kind)
                    changes.check_description(desc)
                except EchoError as e:
                    errs.append(f"{w}: {kind} {n}: {e}")
                if kind == "area" and parent(n) and parent(n) not in areas:
                    errs.append(f"{w}: area {n!r}: its parent {parent(n)!r} is not declared by the bundle or its "
                                "includes")
        for rel, p in b.files.items():
            if rel.split("/")[0] not in DEST_DIRS or "/" not in rel:
                errs.append(f"{w}: files/{rel}: must be under one of {', '.join(DEST_DIRS)}")
            elif rel.startswith("knowledge/"):
                errs += _check_knowledge(f"{w}/files/{rel}", p, tags, areas, lib)
        for d in ("skills", "claude-skills"):
            for skill in sorted({rel.split("/")[1] for rel in b.files if rel.startswith(f"{d}/") and rel.count("/") >= 2}):
                if f"{d}/{skill}/SKILL.md" not in b.files:
                    errs.append(f"{w}: files/{d}/{skill}: no SKILL.md")
        for line in b.skills:
            parts = line.split()
            if len(parts) != 3:
                errs.append(f"{w}: skill binding {line!r}: expected [NAME, AREA, TAG]")
                continue
            skill, area, tag = parts
            if f"skills/{skill}/SKILL.md" not in files:
                errs.append(f"{w}: skill {skill!r} is not delivered by the bundle or its includes")
            if tag != ALL and tag not in tags:
                errs.append(f"{w}: skill {skill}: tag {tag!r} is not declared by the bundle or its includes")
            if area != ALL and area not in areas:
                errs.append(f"{w}: skill {skill}: area {area!r} is not declared by the bundle or its includes")
            if area == ALL and tag == ALL:
                errs.append(f"{w}: skill {skill}: bind it to an area, a tag or both")
        if b.link is not None and (not b.link.strip() or "\n" in b.link):
            errs.append(f"{w}: link must be one non-empty line")
        for h in b.hooks:
            if len(h) != 3 or not all(isinstance(x, str) for x in h) or not h[0].strip() \
                    or any("\n" in x for x in h) or not local.HOOK_ARGS_RE.fullmatch(h[2]):
                errs.append(f"{w}: hook {h!r}: expected [EVENT, MATCHER, ARGS], ARGS = echo.py's arguments, "
                            "lowercase words")
        for g in b.generated:
            if g in b.files or "/" in g:
                errs.append(f"{w}: generated {g!r}: a file directly in _echo/ that the bundle does not deliver")
        for dep, least in b.requires.items():
            if dep not in cat:
                errs.append(f"{w}: requires unknown bundle {dep!r}")
            if not all(x.isdigit() for x in str(least).split(".") if x):
                errs.append(f"{w}: requires {dep} at a bad version {least!r}")
        for bd in b.bindings:
            try:
                triggers.check_trigger(bd.trigger)
            except EchoError as e:
                errs.append(f"{w}: {e}")
            if bd.script not in files:
                errs.append(f"{w}: trigger script {bd.script!r} is not delivered by the bundle or its includes")
    return errs


def _check_knowledge(where: str, path: Path, tags: set[str], areas: set[str], lib) -> list[str]:
    if lib is None:
        return [f"{where}: no {CATALOG} bundle in the source to check knowledge with"]
    knowledge, limits = lib
    kf = knowledge.parse_md(path)
    errs = []
    if kf.area != ALL and kf.area not in areas:
        errs.append(f"{where}: area {kf.area!r} is not declared by the bundle or its includes")
    for s in kf.sections:
        if s.tag not in tags:
            errs.append(f"{where}:{s.line}: tag {s.tag!r} is not declared by the bundle or its includes")
    errs += [f"{where}: {e}" for e in limits.problems(knowledge.merged([kf]))]
    errs += limits.line_problems(where, kf.lines)
    if any(has_cyrillic(l) for l in kf.lines):
        errs.append(f"{where}: cyrillic is not allowed")
    return errs


# --- items: what a bundle delivers, keyed `kind:name` ---------------------------------------------------------

def _hash(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()[:16]


def map_area(area: str, amap: dict[str, str]) -> str:
    """Where the project keeps bundle area `area`: the longest mapped FROM that is the area or its ancestor
    takes it (`tests=qa.tests` maps `tests.unit` to `qa.tests.unit`)."""
    hits = [f for f in amap if area == f or area.startswith(f + ".")]
    if not hits:
        return area
    f = max(hits, key=len)
    return amap[f] + area[len(f):]


def _content(b: Bundle, rel: str, amap: dict[str, str]) -> bytes:
    """The file as the project gets it: a knowledge file names the mapped area on its first line."""
    data = b.files[rel].read_bytes()
    if not rel.startswith("knowledge/") or not amap:
        return data
    lines = data.decode("utf-8-sig").replace("\r\n", "\n").split("\n")
    i = next((i for i, l in enumerate(lines) if l.strip()), None)
    if i is not None:
        lines[i] = map_area(lines[i].strip(), amap)
    return "\n".join(lines).encode("utf-8")


def check_mapping(b: Bundle, amap: dict[str, str]) -> None:
    known = b.area_names()
    for src, dst in amap.items():
        if src not in known:
            raise EchoError(f"bundle {b.name} has no area {src!r} (areas: {', '.join(sorted(known)) or 'none'})")
        if dst != ALL:
            check_name(dst, "area")
        elif any(a.startswith(src + ".") for a in known):
            raise EchoError(f"bundle {b.name}: area {src!r} has children; area {ALL!r} takes none")


def _skill_line(line: str, amap: dict[str, str]) -> str:
    skill, area, tag = line.split()
    return f"{skill} {map_area(area, amap)} {tag}"


def desired(b: Bundle, amap: dict[str, str] | None = None) -> dict[str, str]:
    amap = amap or {}
    items = {f"area:{map_area(n, amap)}": d for n, d in b.areas.items() if map_area(n, amap) != ALL}
    items.update({f"tag:{n}": d for n, d in b.tags.items()})
    items.update({f"file:{rel}": _hash(_content(b, rel, amap)) for rel in b.files})
    items.update({f"skill:{_skill_line(line, amap)}": "bound" for line in b.skills})
    if b.link:
        items[f"link:{b.link}"] = "present"
    items.update({f"hook:{shlex.join(h)}": "present" for h in b.hooks})
    items.update({f"trigger:{bd.line()}": "bound" for bd in b.bindings})
    return items


def _binding(line: str) -> triggers.Binding:
    parts = shlex.split(line)
    return triggers.Binding(parts[0], parts[1], tuple(parts[2:]))


def _skill_lines(project) -> list[str]:
    return skill_lines(project)


def current(project, key: str) -> str | None:
    kind, _, rest = key.partition(":")
    if kind in ("area", "tag"):
        d = changes.dictionary(project, kind)
        return d.description(rest) if d.is_active(rest) else None
    if kind == "file":
        p = project.echo_dir / rest
        return _hash(p.read_bytes()) if p.exists() else None
    if kind == "skill":
        return "bound" if rest in _skill_lines(project) else None
    if kind == "link":
        return "present" if local.has_link(project, rest) else None
    if kind == "hook":
        return "present" if local.has_hook(project, rest) else None
    return "bound" if _binding(rest) in triggers.load(project) else None


def _knowledge(project) -> list[Path]:
    d = project.echo_dir / "knowledge"
    return sorted(d.rglob("*.md")) if d.is_dir() else []


def _in_use(project, tag: str) -> list[str]:
    return [p.relative_to(project.root).as_posix() for p in _knowledge(project)
            if tag in _sections(p.read_text(encoding="utf-8-sig"))[2]]


@dataclass(frozen=True)
class Blocked:
    text: str


def _foreign_children(project, key: str, items: set[str]) -> list[str]:
    """Areas under bundle area `key` that the bundle did not deliver: the project grew them."""
    if not key.startswith("area:"):
        return []
    return [a for a in project.areas().subtree(key[5:]) if f"area:{a}" not in items]


def _check_parents(project, name: str, items: dict[str, str], present: set[str] = frozenset()) -> None:
    """Every area the bundle brings has its parent: the project's, the bundle's or one of `present` (areas
    that bundles synced before it in the same operation bring)."""
    for key in items:
        if not key.startswith("area:") or not parent(key[5:]):
            continue
        p = parent(key[5:])
        if f"area:{p}" not in items and p not in present and not project.areas().is_active(p):
            raise EchoError(f"bundle {name}: area {key[5:]!r} needs its parent, and {p!r} is not an area of the "
                            "project or of the bundle; add it first or map the bundle's area elsewhere")


def _preflight(project, src: Path, plan: list[tuple[str, Bundle, dict[str, str]]]) -> None:
    """What would stop `_sync` halfway through an install or upgrade fails here, before anything changes."""
    present = set()
    for name, b, amap in plan:
        check_mapping(b, amap)
        items = desired(b, amap)
        _check_parents(project, name, items, present)
        present |= {k[5:] for k in items if k.startswith("area:")}
    if any(b.hooks for _, b, _ in plan):
        local.check_hook_files(project)
    _check_limits(project, src, plan)


def _check_limits(project, src: Path, plan: list[tuple[str, Bundle, dict[str, str]]]) -> None:
    """The knowledge after syncing every bundle of `plan` stays within the catalog's limits."""
    lib = _catalog_lib(src)
    if lib is None:
        return
    knowledge, limits = lib
    rec = load_record(project)
    texts = {p.relative_to(project.echo_dir).as_posix(): p.read_text(encoding="utf-8-sig") for p in _knowledge(project)}
    touched = set()
    for name, b, amap in plan:
        for key in rec.get(name, {}).get("items", {}):
            texts.pop(key[5:], None) if key.startswith("file:knowledge/") else None
        for rel in b.files:
            if rel.startswith("knowledge/"):
                texts[rel] = _content(b, rel, amap).decode("utf-8-sig")
                touched.add(_knowledge_area(texts[rel]))
    files = [knowledge.parse_text(t, project.echo_dir / rel) for rel, t in sorted(texts.items())]
    errs = limits.problems(knowledge.merged(files), touched)
    if errs:
        raise EchoError(f"knowledge would exceed the limit; nothing was changed:\n" + "\n".join(errs))


def _apply(project, b: Bundle | None, key: str, want: str | None, notes: list[str], amap: dict[str, str]) -> None:
    kind, _, rest = key.partition(":")
    ref = f"bundle:{b.name if b else '?'}"
    if kind in ("area", "tag"):
        d = changes.dictionary(project, kind)
        if want is None:
            used = _in_use(project, rest) if kind == "tag" else []
            if used:
                notes.append(f"kept tag {rest!r}: project knowledge still uses it ({', '.join(used)})")
            elif d.is_active(rest):
                getattr(changes, f"{kind}_remove")(project, rest, ref=ref)
        elif d.is_active(rest):
            changes.describe(project, kind, rest, want, ref=ref, events=False)
        else:
            getattr(changes, f"{kind}_add")(project, rest, want, ref=ref, events=False)
    elif kind == "file":
        p = project.echo_dir / rest
        if want is None:
            p.unlink(missing_ok=True)
            _prune(p.parent, project.echo_dir)
            if rest.startswith("claude-skills/"):
                placed = project.root / ".claude" / "skills" / rest.split("/", 1)[1]
                placed.unlink(missing_ok=True)
                _prune(placed.parent, project.root)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(_content(b, rest, amap))
    elif kind == "skill":
        lines = _skill_lines(project)
        lines = lines + [rest] if want else [l for l in lines if l != rest]
        save_skill_lines(project, lines)
    elif kind == "link":
        if want:
            local.ensure_links(project, [rest])
        else:
            local.remove_link(project, rest)
    elif kind == "hook":
        if want:
            local.ensure_hooks(project, [rest])
        else:
            local.remove_hook(project, rest)
    elif want is None:
        triggers.remove(project, _binding(rest))
    else:
        triggers.add(project, _binding(rest))


def _prune(d: Path, stop: Path) -> None:
    """Removes `d` and its parents up to `stop` (excluded) while they hold nothing but `__pycache__`."""
    while d != stop and stop in d.parents and d.is_dir() and all(c.name == "__pycache__" for c in d.iterdir()):
        shutil.rmtree(d)
        d = d.parent


def _sorted_ops(ops: list[tuple[str, str | None]]) -> list[tuple[str, str | None]]:
    kind = lambda key: KIND_ORDER.index(key.split(":", 1)[0])  # noqa: E731
    removals = sorted((o for o in ops if o[1] is None), key=lambda o: -kind(o[0]))
    adds = sorted((o for o in ops if o[1] is not None), key=lambda o: kind(o[0]))
    # Areas and tags go last: a tag is kept while knowledge uses it, so the bundle's files must be updated first.
    words = [o for o in removals if o[0].startswith(("area:", "tag:"))]
    return [o for o in removals if o not in words] + adds + words


def _describe_conflict(name: str, key: str, old, cur, want) -> str:
    if isinstance(cur, Blocked):
        return f"  {key}: {cur.text}"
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


def _sync(project, name: str, b: Bundle | None, mode: str | None, amap: dict[str, str] | None = None) -> list[str]:
    """Brings the project to bundle `b` (None = remove `name`). `amap`: the area mapping (None = the recorded
    one). Returns notes; raises BundleConflict."""
    if mode not in (None, *MODES):
        raise EchoError(f"mode must be one of {MODES}")
    rec = load_record(project)
    amap = rec.get(name, {}).get("areas", {}) if amap is None else amap
    if b is not None:
        check_mapping(b, amap)
    old_items = rec.get(name, {}).get("items", {})
    new_items = desired(b, amap) if b else {}
    for key in [k for k in new_items if k.startswith("area:") and k not in old_items]:
        if current(project, key) is not None:  # the project's own area: a bundle never describes it
            del new_items[key]
    _check_parents(project, name, new_items)
    others = {k for n, r in rec.items() if n != name for k in r["items"]}
    ops, conflicts = [], []
    for key in sorted(set(old_items) | set(new_items)):
        old, want, cur = old_items.get(key), new_items.get(key), current(project, key)
        if (want is None and key in others) or cur == want:
            continue
        grown = _foreign_children(project, key, set(old_items) | set(new_items)) if want is None else []
        if grown and cur == old:  # removing the area would take the project's own areas under it
            conflicts.append((key, old, Blocked(f"the project has areas under it: {', '.join(grown)}"), want))
            continue
        if cur == old:
            ops.append((key, want))
        else:
            conflicts.append((key, old, cur, want))
    # removing an area takes its subtree: not while an area under it stays (a conflict, another bundle's)
    stay = [k[5:] for k in [c[0] for c in conflicts] + sorted(others) if k.startswith("area:")]
    for op in [o for o in ops if o[0].startswith("area:") and o[1] is None]:
        under = [a for a in stay if a.startswith(op[0][5:] + ".")]
        if under:
            ops.remove(op)
            conflicts.append((op[0], old_items.get(op[0]), Blocked(f"areas under it stay: {', '.join(under)}"),
                              None))
    if conflicts and mode is None:
        lines = [_describe_conflict(name, *c) for c in conflicts]
        raise BundleConflict(f"bundle {name}: the project changed what the bundle delivered; nothing was changed.\n"
                             + "\n".join(lines) + "\nShow this to the user; rerun with --keep (keep the project's "
                             "versions) or --take (take the bundle's).")
    if mode == "take":
        ops += [(key, want) for key, _, _, want in conflicts]
    notes = [f"kept the project's {key}" for key, *_ in conflicts] if mode == "keep" else []
    for key, want in _sorted_ops(ops):
        _apply(project, b, key, want, notes, amap)
    rec = load_record(project)
    if b is None:
        for g in rec.get(name, {}).get("generated", []):
            (project.echo_dir / g).unlink(missing_ok=True)
        rec.pop(name, None)
    else:
        rec[name] = {"version": b.version, "includes": b.includes, "items": new_items}
        if amap:
            rec[name]["areas"] = amap
        if b.generated:
            rec[name]["generated"] = b.generated
    _save_record(project, rec)
    return notes


def _finish(project) -> list[str]:
    triggers.install_hooks(project)
    out = [l for l in local.place(project) if l.startswith("skipped ")]
    return out + [f"{BUNDLES_CHANGED} failed: {e}" for e in triggers.run(project, BUNDLES_CHANGED, [])]


def parse_mapping(pairs: list[str]) -> dict[str, str]:
    """`FROM=TO` pairs: the bundle's area FROM goes to the project's area TO (`*` = any area)."""
    out = {}
    for p in pairs:
        src, sep, dst = p.partition("=")
        if not sep or not src.strip() or not dst.strip():
            raise EchoError(f"--area expects FROM=TO, got {p!r}")
        out[src.strip()] = dst.strip()
    return out


def _version_key(text: str) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in str(text).split("."))
    except ValueError:
        return (0,)


def _check_requires(cat: dict[str, Bundle], final: dict[str, str]) -> None:
    """A bundle that needs another installed bundle at a least version refuses a selective upgrade that would leave
    the two apart: the trigger, runner or slot manager between them would speak different languages."""
    for name, version in final.items():
        b = cat.get(name)
        if b is None:
            continue
        for dep, least in b.requires.items():
            have = final.get(dep)
            if have is not None and _version_key(have) < _version_key(least):
                raise BundleConflict(
                    f"{name} {version} needs {dep} {least} or newer, installed {have}: upgrade them together "
                    f"(`python _echo/echo.py bundle upgrade {name} {dep}`)")


def install(project, src: Path, name: str, mode: str | None = None, areas: dict[str, str] | None = None) -> list[str]:
    """`areas` maps the areas of bundle `name` (not of its includes) onto the project's."""
    cat = catalog(src)
    rec = load_record(project)
    if areas and name in rec:
        raise EchoError(f"bundle {name!r} is already installed; its areas are mapped at install")
    plan = [(n, cat[n], areas if n == name and areas else {}) for n in closure(cat, name) if n not in rec]
    final = {n: r.get("version", "0") for n, r in rec.items()}
    final.update({n: b.version for n, b, _ in plan})
    _check_requires(cat, final)
    _preflight(project, src, plan)
    out = []
    for n, b, amap in plan:
        out += _sync(project, n, b, mode, amap)
        append_event(project, "bundle_installed", head_sha(project.root), name=n, version=cat[n].version,
                     **({"areas": amap} if amap else {}))
        out.append(f"installed {n} {cat[n].version}")
    out += _finish(project)
    if any(b.hooks for _, b, _ in plan):
        out += [f"no agent hook in {s}" for s in local.skipped_hook_files(project)]
    return out or [f"{name} is already installed"]


def upgrade(project, src: Path, names: list[str] | None = None, mode: str | None = None) -> list[str]:
    cat = catalog(src)
    rec = load_record(project)
    wanted = names or sorted(rec)
    order = [n for w in wanted for n in closure(cat, w)]
    final = {n: r.get("version", "0") for n, r in rec.items()}
    final.update({n: cat[n].version for n in dict.fromkeys(order)})
    _check_requires(cat, final)
    _preflight(project, src, [(n, cat[n], rec.get(n, {}).get("areas", {})) for n in dict.fromkeys(order)
                                 if n not in rec or rec[n]["version"] != cat[n].version
                                 or rec[n]["items"] != _expected(project, cat[n], rec[n])])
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
        elif rec[n]["items"] != _expected(project, cat[n], rec[n]):  # source changed, same version (echo development)
            out += _sync(project, n, cat[n], mode)
            out.append(f"updated {n} {cat[n].version} (same version)")
    out += _finish(project)
    return out or ["everything is up to date"]


def _expected(project, b: Bundle, r: dict) -> dict[str, str]:
    """What `_sync` would record now: the project's own areas it found at install are not the bundle's."""
    items = desired(b, r.get("areas"))
    return {k: v for k, v in items.items() if not (k.startswith("area:") and k not in r["items"]
                                                   and current(project, k) is not None)}


def remove(project, name: str, mode: str | None = None) -> list[str]:
    rec = load_record(project)
    if name not in rec:
        raise EchoError(f"bundle {name!r} is not installed")
    users = [n for n, r in rec.items() if name in r.get("includes", [])]
    if users:
        raise EchoError(f"bundle {name!r} is included by {', '.join(users)}; remove those first")
    if any(k.startswith("hook:") for k in rec[name]["items"]):
        local.check_hook_files(project)
    out = _sync(project, name, None, mode)
    append_event(project, "bundle_removed", head_sha(project.root), name=name, version=rec[name]["version"])
    out += _finish(project)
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
