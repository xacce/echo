"""Knowledge texts: `new`, `set`, `unset`; and what the catalog does when an area or tag changes."""
import sys
from pathlib import Path

from echo_lib import changes as dictionary
from echo_lib.bundles import load_record
from echo_lib.errors import EchoError
from echo_lib.gitinfo import head_sha_or_none as head_sha
from echo_lib.history import append_event
from echo_lib.project import ALL, write_text

from . import records
from .base import build
from .knowledge import (HEADER_RE, KnowledgeFile, Section, knowledge_files, legacy_path, merged, parse_md, read_md,
                        render_md, section_path)
from .validate import validate_files


def _compress_current(project) -> bool:
    """Whether the installed compress understands the project handoff (>= 13). An older compress resolves its project
    from the git toplevel, so firing it from a nested `--root child` would queue the parent's knowledge: say so and
    refuse the trigger, never queue work for the wrong checkout."""
    rec = load_record(project)
    c = rec.get("compress")
    if not c:
        return True
    try:
        version = tuple(int(x) for x in str(c.get("version", "0")).split("."))
    except ValueError:
        version = (0,)
    if version >= (13,):
        return True
    print(f"warning: compress {c.get('version')} is older than this catalog: its knowledge-changed trigger reads the "
          "parent checkout, so this change is not compressed; upgrade compress first", file=sys.stderr)
    return False


def _rel(project, path: Path) -> str:
    return path.relative_to(project.root).as_posix()


def _require(project, area: str, tag: str | None) -> None:
    if area != ALL and not project.areas().is_active(area):
        raise EchoError(f"unknown area {area!r}")
    if tag is not None and not project.tags().is_active(tag):
        raise EchoError(f"unknown tag {tag!r}")


def _refresh(kf: KnowledgeFile) -> None:
    kf.lines = render_md(kf).rstrip("\n").split("\n")


def _old_text(files: list[KnowledgeFile], area: str, tag: str | None) -> str:
    v = merged([kf for kf in files if kf.area == area]).get(area, {"common": "", "tags": {}})
    return v["common"] if tag is None else v["tags"].get(tag, "")


def _commit_files(project, files: list[KnowledgeFile], changed: list[KnowledgeFile]) -> None:
    for kf in changed:
        _refresh(kf)
    errs = validate_files(project, files, files)
    if errs:
        raise EchoError("\n".join(errs))


def _empty(kf: KnowledgeFile) -> bool:
    return not kf.common and not kf.sections


def _write(project, changed: list[KnowledgeFile]) -> None:
    """The project's file left with no text and no tag is deleted, with its folder when that is left empty; a
    bundle's file stays (the bundle delivered it)."""
    for kf in changed:
        if _empty(kf) and not _owner(project, kf.path):
            kf.path.unlink(missing_ok=True)
            _prune(kf.path.parent, project.knowledge_dir)
        else:
            write_text(kf.path, render_md(kf))


def _prune(d: Path, stop: Path) -> None:
    while d != stop and d.is_dir() and not any(d.iterdir()):
        d.rmdir()
        d = d.parent


def _owner(project, path: Path) -> str | None:
    rel = path.resolve().relative_to(project.echo_dir.resolve()).as_posix()
    return next((n for n, r in load_record(project).items() if f"file:{rel}" in r.get("items", {})), None)


def _target(project, area: str, file: str | None, tag: str | None = None) -> Path:
    """The project's file that `new`/`set`/`unset` write: `file` (a name under knowledge/) or the section's own
    (knowledge/AREA/TAG.md). A file a bundle delivered belongs to the bundle: the project writes its own next to it."""
    path = section_path(project, area, tag) if file is None else project.knowledge_dir / file
    if project.knowledge_dir.resolve() not in path.resolve().parents or path.suffix != ".md":
        raise EchoError(f"--file must be a .md file under _echo/knowledge/, got {file!r}")
    owner = _owner(project, path)
    if owner:
        rel = path.resolve().relative_to(project.echo_dir.resolve()).as_posix()
        raise EchoError(f"_echo/{rel} is delivered by bundle {owner}; write the project's text to another file "
                        "(--file NAME.md)")
    return path


def _legacy(project, files: list[KnowledgeFile], area: str) -> KnowledgeFile | None:
    """The area's old file of every section (knowledge/AREA.md), when the project still has one of its own."""
    path = legacy_path(project, area)
    kf = next((f for f in files if f.path.resolve() == path.resolve()), None)
    return kf if kf is not None and kf.area == area and not _owner(project, path) else None


def _has(kf: KnowledgeFile, tag: str | None) -> bool:
    return bool(kf.common) if tag is None else any(s.tag == tag for s in kf.sections)


def _cut(kf: KnowledgeFile, tag: str | None) -> None:
    if tag is None:
        kf.common = ""
    else:
        kf.sections = [s for s in kf.sections if s.tag != tag]


def _load_target(project, files: list[KnowledgeFile], area: str, path: Path) -> KnowledgeFile:
    kf = next((f for f in files if f.path.resolve() == path.resolve()), None)
    if kf is None:
        kf = KnowledgeFile(path=path, area=area)
        files.append(kf)
    elif kf.area != area:
        raise EchoError(f"{_rel(project, path)} belongs to area {kf.area!r}, not {area!r}")
    return kf


def own_text(project, area: str, tag: str | None) -> str:
    """The project's own text of a section (what `set` without --file replaces); bundles' files not counted."""
    files = [parse_md(p) for p in knowledge_files(project)]
    path = section_path(project, area, tag)
    own = [f for f in files if f.path.resolve() == path.resolve() and f.area == area]
    return _old_text(own + [f for f in [_legacy(project, files, area)] if f is not None], area, tag)


def new_file(project, area: str, tags: list[str], file: str | None = None) -> list[Path]:
    """Empty sections to fill: with `file`, one file holding them all; else a file per section (the common
    text's when no tag is given)."""
    _require(project, area, None)
    for t in tags:
        _require(project, area, t)
    if file is not None:
        made = [(_target(project, area, file), tags)]
    else:
        made = [(_target(project, area, None, t), [t]) for t in (tags or [None])]
    for path, _ in made:
        if path.exists():
            raise EchoError(f"{_rel(project, path)} already exists")
    sha = head_sha(project.root)
    for path, ts in made:
        kf = KnowledgeFile(path=path, area=area, sections=[Section(t, 0, "") for t in ts if t is not None])
        append_event(project, "new", sha, path=_rel(project, path), area=area, tags=[t for t in ts if t])
        write_text(kf.path, render_md(kf))
    build(project)
    return [path for path, _ in made]


def set_text(project, area: str, tag: str | None, text: str, ref: str | None = None,
             file: str | None = None) -> None:
    """Replaces the common text (tag None) or a tag's text in one file of the area; other files keep theirs.
    Without `file` that is the section's own file; the section leaves the area's old file of every section."""
    _require(project, area, tag)
    sha = head_sha(project.root)
    text = text.strip()
    if any(HEADER_RE.match(line) for line in text.split("\n")):
        raise EchoError("text must not contain header lines (# ...)")
    files = [parse_md(p) for p in knowledge_files(project)]
    kf = _load_target(project, files, area, _target(project, area, file, tag))
    old_files = [kf]
    changed = [kf]
    legacy = _legacy(project, files, area) if file is None else None
    if legacy is not None and legacy is not kf and _has(legacy, tag):
        old_files.append(legacy)
        changed.append(legacy)
    old = _old_text(old_files, area, tag)
    for f in changed[1:]:
        _cut(f, tag)
    if tag is None:
        kf.common = text
    else:
        s = next((s for s in kf.sections if s.tag == tag), None)
        if s is None:
            kf.sections.append(Section(tag, 0, text))
        else:
            s.text = text
    _commit_files(project, files, changed)
    append_event(project, "set", sha, area=area, tag=tag, old=old, new=text, ref=ref, path=_rel(project, kf.path))
    _write(project, changed)
    build(project)
    records.apply_ref(project, ref, f"set {area}" + (f" / {tag}" if tag else ""))
    if not _compress_current(project):
        return
    from echo_lib import triggers
    for e in triggers.run(project, "echo:knowledge-changed", [area, tag or "", _rel(project, kf.path), ref or ""]):
        print(f"warning: {e}", file=sys.stderr)


def unset_text(project, area: str, tag: str, ref: str | None = None, file: str | None = None) -> None:
    """Removes a tag's text from one file: `file`, or the section's own file, or the area's old file."""
    _require(project, area, tag)
    sha = head_sha(project.root)
    files = [parse_md(p) for p in knowledge_files(project)]
    paths = [_target(project, area, file, tag)]
    if file is None:
        paths.append(legacy_path(project, area))
    kf = next((f for p in paths for f in files
               if f.path.resolve() == p.resolve() and f.area == area and any(s.tag == tag for s in f.sections)), None)
    if kf is None or (file is None and kf.path.resolve() == paths[1].resolve() and _legacy(project, files, area) is None):
        raise EchoError(f"{_rel(project, paths[0])} has no tag {tag!r} in area {area!r}")
    old = _old_text([kf], area, tag)
    _cut(kf, tag)
    append_event(project, "unset", sha, area=area, tag=tag, old=old, ref=ref, path=_rel(project, kf.path))
    _write(project, [kf])
    build(project)


def _gone_with(area: str, name: str, areas) -> bool:
    """A subtree goes deepest first, one notification per area, with the whole subtree already out of the
    dictionary: each notification drops the files of every removed area on `name`'s branch, so that no file
    is left with an unknown area in between."""
    if area == name:
        return True
    related = area.startswith(name + ".") or name.startswith(area + ".")
    return related and area != ALL and not areas.is_active(area)


def _drop(project, kind: str, name: str, ref: str | None) -> None:
    """The area or tag is gone from the dictionary: its knowledge goes too, journaled so nothing is lost."""
    sha = head_sha(project.root)
    areas = project.areas()
    for p in knowledge_files(project):
        kf = parse_md(p)
        if kind == "area" and _gone_with(kf.area, name, areas):
            append_event(project, "area_removed", sha, name=kf.area, path=_rel(project, p), content=read_md(p),
                         ref=ref)
            p.unlink()
            _prune(p.parent, project.knowledge_dir)
        elif kind == "tag" and (hit := [s for s in kf.sections if s.tag == name]):
            for s in hit:
                append_event(project, "tag_removed", sha, name=name, path=_rel(project, p), area=kf.area,
                             text=s.text, ref=ref)
            kf.sections = [s for s in kf.sections if s.tag != name]
            _write(project, [kf])


def on_dictionary(project, kind: str, action: str, name: str, ref: str | None = None) -> None:
    """`echo:dictionary-changed`: the core changed an area or tag."""
    if action == "remove":
        _drop(project, kind, name, ref)
    build(project)
    if action in ("add", "describe"):
        records.apply_ref(project, ref, f"{kind} {action} {name}")


def area_add(project, name: str, description: str, ref: str | None = None) -> None:
    dictionary.area_add(project, name, description, ref, events=False)
    on_dictionary(project, "area", "add", name, ref)


def tag_add(project, name: str, description: str, ref: str | None = None) -> None:
    dictionary.tag_add(project, name, description, ref, events=False)
    on_dictionary(project, "tag", "add", name, ref)


def describe(project, kind: str, name: str, description: str, ref: str | None = None) -> None:
    dictionary.describe(project, kind, name, description, ref, events=False)
    on_dictionary(project, kind, "describe", name, ref)


def area_remove(project, name: str, ref: str | None = None) -> None:
    gone = project.areas().subtree(name) + [name]  # the core removes the subtree with it
    dictionary.area_remove(project, name, ref, events=False)
    for n in gone:
        on_dictionary(project, "area", "remove", n, ref)


def tag_remove(project, name: str, ref: str | None = None) -> None:
    dictionary.tag_remove(project, name, ref, events=False)
    on_dictionary(project, "tag", "remove", name, ref)
