from pathlib import Path

from . import index
from .base import build
from .errors import EchoError, check_name, has_cyrillic
from .gitinfo import head_sha_or_none as head_sha
from .history import append_event
from .knowledge import HEADER_RE, KnowledgeFile, Section, knowledge_files, merged, parse_md, read_md, render_md
from .project import ALL, DESC_LIMIT, write_text
from .validate import validate_files


def _rel(project, path: Path) -> str:
    return path.relative_to(project.root).as_posix()


def _primary_path(project, area: str) -> Path:
    return project.knowledge_dir / ("_all.md" if area == ALL else f"{area}.md")


def _require(project, area: str, tag: str | None) -> None:
    if area == ALL and tag is None:
        raise EchoError(f"area {ALL!r} has tag texts only")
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


def _write(changed: list[KnowledgeFile]) -> None:
    for kf in changed:
        write_text(kf.path, render_md(kf))


def new_file(project, area: str, tags: list[str]) -> Path:
    _require(project, area, None)
    for t in tags:
        _require(project, area, t)
    path = _primary_path(project, area)
    if path.exists():
        raise EchoError(f"{_rel(project, path)} already exists")
    sha = head_sha(project.root)
    kf = KnowledgeFile(path=path, area=area, sections=[Section(t, 0, "") for t in tags])
    append_event(project, "new", sha, path=_rel(project, path), area=area, tags=list(tags))
    _write([kf])
    build(project)
    return path


def set_text(project, area: str, tag: str | None, text: str, ref: str | None = None) -> None:
    _require(project, area, tag)
    sha = head_sha(project.root)
    text = text.strip()
    if any(HEADER_RE.match(line) for line in text.split("\n")):
        raise EchoError("text must not contain header lines (# ...)")
    files = [parse_md(p) for p in knowledge_files(project)]
    primary_path = _primary_path(project, area)
    old = _old_text([kf for kf in files if area != ALL or kf.path == primary_path], area, tag)
    primary = next((kf for kf in files if kf.path == primary_path), None)
    if primary is not None and primary.area != area:
        raise EchoError(f"{_rel(project, primary_path)} belongs to area {primary.area!r}, not {area!r}")
    if primary is None:
        primary = KnowledgeFile(path=primary_path, area=area)
        files.append(primary)
    changed = []
    for kf in files:
        # area * gathers texts from many files (bundles deliver their own); the project's text is _all.md only
        if kf.area != area or area == ALL and kf is not primary:
            continue
        if tag is None:
            if kf.common:
                kf.common = ""
                changed.append(kf)
        else:
            idx = next((i for i, s in enumerate(kf.sections) if s.tag == tag), None)
            if kf is primary:
                if idx is None:
                    kf.sections.append(Section(tag, 0, text))
                else:
                    kf.sections[idx].text = text
            elif idx is not None:
                del kf.sections[idx]
                changed.append(kf)
    if tag is None:
        primary.common = text
    if primary not in changed:
        changed.append(primary)
    _commit_files(project, files, changed)
    append_event(project, "set", sha, area=area, tag=tag, old=old, new=text, ref=ref)
    _write(changed)
    build(project)


def unset_text(project, area: str, tag: str, ref: str | None = None) -> None:
    _require(project, area, tag)
    sha = head_sha(project.root)
    files = [parse_md(p) for p in knowledge_files(project)]
    changed = [kf for kf in files if kf.area == area and any(s.tag == tag for s in kf.sections)
               and (area != ALL or kf.path == _primary_path(project, ALL))]
    if not changed:
        raise EchoError(f"area {area!r} has no tag {tag!r}")
    old = _old_text(changed, area, tag)
    for kf in changed:
        kf.sections = [s for s in kf.sections if s.tag != tag]
    append_event(project, "unset", sha, area=area, tag=tag, old=old, ref=ref)
    _write(changed)
    build(project)


def check_description(description: str) -> str:
    description = " ".join(description.split())
    if not description:
        raise EchoError("description is empty")
    if has_cyrillic(description):
        raise EchoError("description has cyrillic")
    if len(description) > DESC_LIMIT:
        raise EchoError(f"description {len(description)} > {DESC_LIMIT} chars")
    return description


def _dictionary(project, kind: str):
    return project.areas() if kind == "area" else project.tags()


def _dict_add(project, kind: str, name: str, description: str, ref: str | None) -> None:
    check_name(name, kind)
    description = check_description(description)
    d = _dictionary(project, kind)
    if d.is_active(name):
        raise EchoError(f"{kind} {name!r} already exists")
    sha = head_sha(project.root)
    append_event(project, f"{kind}_added", sha, name=name, description=description, ref=ref)
    d.add(name, description)
    d.save()
    build(project)
    index.write(project)


def area_add(project, name: str, description: str, ref: str | None = None) -> None:
    _dict_add(project, "area", name, description, ref)


def tag_add(project, name: str, description: str, ref: str | None = None) -> None:
    _dict_add(project, "tag", name, description, ref)


def describe(project, kind: str, name: str, description: str, ref: str | None = None) -> None:
    description = check_description(description)
    d = _dictionary(project, kind)
    if not d.is_active(name):
        raise EchoError(f"unknown {kind} {name!r}")
    sha = head_sha(project.root)
    append_event(project, f"{kind}_described", sha, name=name, old=d.description(name), new=description, ref=ref)
    d.add(name, description)
    d.save()
    index.write(project)


def area_remove(project, name: str, ref: str | None = None) -> None:
    d = project.areas()
    if not d.is_active(name):
        raise EchoError(f"unknown area {name!r}")
    sha = head_sha(project.root)
    for p in knowledge_files(project):
        if parse_md(p).area == name:
            append_event(project, "area_removed", sha, name=name, path=_rel(project, p), content=read_md(p), ref=ref)
            p.unlink()
    append_event(project, "area_marked_removed", sha, name=name, ref=ref)
    d.mark_removed(name)
    d.save()
    build(project)
    index.write(project)


def tag_remove(project, name: str, ref: str | None = None) -> None:
    d = project.tags()
    if not d.is_active(name):
        raise EchoError(f"unknown tag {name!r}")
    sha = head_sha(project.root)
    for p in knowledge_files(project):
        kf = parse_md(p)
        hit = [s for s in kf.sections if s.tag == name]
        if not hit:
            continue
        for s in hit:
            append_event(project, "tag_removed", sha, name=name, path=_rel(project, p), area=kf.area, text=s.text, ref=ref)
        kf.sections = [s for s in kf.sections if s.tag != name]
        _write([kf])
    append_event(project, "tag_marked_removed", sha, name=name, ref=ref)
    d.mark_removed(name)
    d.save()
    build(project)
    index.write(project)
