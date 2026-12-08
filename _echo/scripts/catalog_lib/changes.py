"""Knowledge texts: `new`, `set`, `unset`; and what the catalog does when an area or tag changes."""
import sys
from pathlib import Path

from echo_lib import changes as dictionary
from echo_lib.bundles import load_record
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


def _target(project, area: str, file: str | None) -> Path:
    """The project's file that `new`/`set`/`unset` write: `file` (a name under knowledge/) or the area's own.
    A file a bundle delivered belongs to the bundle: the project writes its own file next to it."""
    path = _primary_path(project, area) if file is None else project.knowledge_dir / file
    if project.knowledge_dir.resolve() not in path.resolve().parents or path.suffix != ".md":
        raise EchoError(f"--file must be a .md file under _echo/knowledge/, got {file!r}")
    rel = path.resolve().relative_to(project.echo_dir.resolve()).as_posix()
    owner = next((n for n, r in load_record(project).items() if f"file:{rel}" in r.get("items", {})), None)
    if owner:
        raise EchoError(f"_echo/{rel} is delivered by bundle {owner}; write the project's text to another file "
                        "(--file NAME.md)")
    return path


def _load_target(project, files: list[KnowledgeFile], area: str, path: Path) -> KnowledgeFile:
    kf = next((f for f in files if f.path.resolve() == path.resolve()), None)
    if kf is None:
        kf = KnowledgeFile(path=path, area=area)
        files.append(kf)
    elif kf.area != area:
        raise EchoError(f"{_rel(project, path)} belongs to area {kf.area!r}, not {area!r}")
    return kf


def new_file(project, area: str, tags: list[str], file: str | None = None) -> Path:
    _require(project, area, None)
    for t in tags:
        _require(project, area, t)
    path = _target(project, area, file)
    if path.exists():
        raise EchoError(f"{_rel(project, path)} already exists")
    sha = head_sha(project.root)
    kf = KnowledgeFile(path=path, area=area, sections=[Section(t, 0, "") for t in tags])
    append_event(project, "new", sha, path=_rel(project, path), area=area, tags=list(tags))
    _write([kf])
    build(project)
    return path


def set_text(project, area: str, tag: str | None, text: str, ref: str | None = None,
             file: str | None = None) -> None:
    """Replaces the common text (tag None) or a tag's text in one file of the area; other files keep theirs."""
    _require(project, area, tag)
    sha = head_sha(project.root)
    text = text.strip()
    if any(HEADER_RE.match(line) for line in text.split("\n")):
        raise EchoError("text must not contain header lines (# ...)")
    files = [parse_md(p) for p in knowledge_files(project)]
    kf = _load_target(project, files, area, _target(project, area, file))
    old = _old_text([kf], area, tag)
    if tag is None:
        kf.common = text
    else:
        s = next((s for s in kf.sections if s.tag == tag), None)
        if s is None:
            kf.sections.append(Section(tag, 0, text))
        else:
            s.text = text
    _commit_files(project, files, [kf])
    append_event(project, "set", sha, area=area, tag=tag, old=old, new=text, ref=ref, path=_rel(project, kf.path))
    _write([kf])
    build(project)
    from echo_lib import triggers
    for e in triggers.run(project, "echo:knowledge-changed", [area, tag or "", _rel(project, kf.path), ref or ""]):
        print(f"warning: {e}", file=sys.stderr)


def unset_text(project, area: str, tag: str, ref: str | None = None, file: str | None = None) -> None:
    _require(project, area, tag)
    sha = head_sha(project.root)
    path = _target(project, area, file)
    files = [parse_md(p) for p in knowledge_files(project)]
    kf = next((f for f in files if f.path.resolve() == path.resolve() and f.area == area), None)
    if kf is None or not any(s.tag == tag for s in kf.sections):
        raise EchoError(f"{_rel(project, path)} has no tag {tag!r} in area {area!r}")
    old = _old_text([kf], area, tag)
    kf.sections = [s for s in kf.sections if s.tag != tag]
    append_event(project, "unset", sha, area=area, tag=tag, old=old, ref=ref, path=_rel(project, kf.path))
    _write([kf])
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
