"""Knowledge texts: `new`, `set`, `unset`; and what the catalog does when an area or tag changes."""
from pathlib import Path

from echo_lib import changes as dictionary
from echo_lib.errors import EchoError
from echo_lib.gitinfo import head_sha_or_none as head_sha
from echo_lib.history import append_event
from echo_lib.project import ALL, write_text

from . import index
from .base import build
from .knowledge import HEADER_RE, KnowledgeFile, Section, knowledge_files, merged, parse_md, read_md, render_md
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


def _drop(project, kind: str, name: str, ref: str | None) -> None:
    """The area or tag is gone from the dictionary: its knowledge goes too, journaled so nothing is lost."""
    sha = head_sha(project.root)
    for p in knowledge_files(project):
        kf = parse_md(p)
        if kind == "area" and kf.area == name:
            append_event(project, "area_removed", sha, name=name, path=_rel(project, p), content=read_md(p), ref=ref)
            p.unlink()
        elif kind == "tag" and (hit := [s for s in kf.sections if s.tag == name]):
            for s in hit:
                append_event(project, "tag_removed", sha, name=name, path=_rel(project, p), area=kf.area,
                             text=s.text, ref=ref)
            kf.sections = [s for s in kf.sections if s.tag != name]
            _write([kf])


def on_dictionary(project, kind: str, action: str, name: str, ref: str | None = None) -> None:
    """`echo:dictionary-changed`: the core changed an area or tag."""
    if action == "remove":
        _drop(project, kind, name, ref)
    build(project)
    index.write(project)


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
