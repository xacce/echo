"""The project's own knowledge, areas and tags: files of the local unit (`_echo/local/knowledge|areas|tags/`). These
commands write only there; a bundle's are its own (local disables or overrides one). A knowledge text written
without `--file` goes where the catalog reads it: the local file that holds the section; else the area's flat file
(`knowledge/<area>.md`: a local file of the area outside its folder); else the section's own file,
`knowledge/<area>/<tag>.md` (`_all` for any area, `_common` for the common text): an area is never split into a second
file by a `set`, and in a folder branches that change different sections never touch one file."""
import json
from pathlib import Path

from . import dictionary, files, knowledge, records
from .dictionary import ALL, DIRS
from .knowledge import HEADER, KnowledgeFile, Section
from .search import ANY_DIR, COMMON

LOCAL = Path("_echo") / "local"


def local_dir(api) -> Path:
    d = api.project.root / LOCAL
    if not (d / "unit.json").is_file():
        raise api.EchoError(f"no {LOCAL.as_posix()}/unit.json: the project's unit is made by echo-install init")
    return d


def _is_local(fid: str) -> bool:
    return fid.startswith("local:")


def _under(path: Path, folder: Path) -> bool:
    return folder.resolve() in path.resolve().parents


def _target(api, cat, area: str, tag: str | None, file: str | None) -> Path:
    kdir = local_dir(api) / "knowledge"
    if file is None:
        return _section_file(api, cat, kdir, area, tag)
    path = kdir / file
    if not _under(path, kdir) or path.suffix != ".md":
        raise api.EchoError(f"--file: a .md file under {LOCAL.as_posix()}/knowledge/, got {file!r}")
    return path


def _section_file(api, cat, kdir: Path, area: str, tag: str | None) -> Path:
    """The local file a section's text without `--file` is read from and written to (see the module's doc)."""
    own = sorted((kf for kf in cat.files if kf.area == area and _under(kf.path, kdir)), key=lambda kf: kf.path.as_posix())
    holding = [kf for kf in own if (kf.common if tag is None else any(s.tag == tag for s in kf.sections))]
    if len(holding) > 1:
        names = ", ".join(kf.path.relative_to(kdir).as_posix() for kf in holding)
        raise api.EchoError(f"{'the common text' if tag is None else f'tag {tag!r}'} of area {area!r} is in several "
                            f"local files ({names}): name one with --file")
    if holding:
        return holding[0].path
    folder = kdir / (ANY_DIR if area == ALL else area)
    flat = [kf for kf in own if not _under(kf.path, folder)]
    return flat[0].path if flat else folder / f"{tag or COMMON}.md"


def _known(api, cat, area: str, tag: str | None) -> None:
    if area != ALL and not cat.areas.is_active(area):
        raise api.EchoError(f"unknown area {area!r}")
    if tag is not None and not cat.tags.is_active(tag):
        raise api.EchoError(f"unknown tag {tag!r}")


def _file_at(cat, path: Path) -> KnowledgeFile | None:
    return next((kf for kf in cat.files if kf.path.resolve() == path.resolve()), None)


def own_text(api, cat, area: str, tag: str | None) -> str:
    """The project's own text of a section, in its own file (what `set` without `--file` replaces)."""
    _known(api, cat, area, tag)
    kf = _file_at(cat, _target(api, cat, area, tag, None))
    return knowledge.text_of(kf, tag) if kf is not None and kf.area == area else ""


def set_text(api, cat, area: str, tag: str | None, text: str, ref: str | None, file: str | None) -> Path:
    """Replaces the common text (tag None) or a tag's text in one local file; nothing is written when the result
    breaks a rule (unknown names, width, the lines limit of the merged texts)."""
    _known(api, cat, area, tag)
    text = text.strip()
    if any(HEADER.match(line) for line in text.split("\n")):
        raise api.EchoError("the text may not hold header lines (# ...)")
    path = _target(api, cat, area, tag, file)
    kf = _file_at(cat, path) or KnowledgeFile(path=path, area=area, fid=f"local:knowledge/{path.name}")
    if kf.area != area:
        raise api.EchoError(f"{path.relative_to(api.project.root).as_posix()} is of area {kf.area!r}, not {area!r}")
    if tag is None:
        kf.common = text
    else:
        s = next((s for s in kf.sections if s.tag == tag), None)
        if s is None:
            kf.sections.append(Section(tag, 0, text))
        else:
            s.text = text
    body = knowledge.render(kf)
    _commit(api, cat, kf, body)
    records.apply_ref(api, ref, f"set {area}" + (f" / {tag}" if tag else ""))
    rel = path.relative_to(api.project.root).as_posix()
    api.point("catalog:changed").call({"area": area, "tag": tag, "path": rel, "ref": ref})
    return path


def _commit(api, cat, kf: KnowledgeFile, body: str) -> None:
    new = knowledge.parse(body, kf.path, kf.fid)
    others = [f for f in cat.files if f.path.resolve() != kf.path.resolve()]
    errs = cat.file_problems(new) + cat.limit_problems(knowledge.merged(others + [new]))
    if errs:
        raise api.EchoError("nothing changed:\n" + "\n".join(errs))
    files.write(kf.path, body)


def unset_text(api, cat, area: str, tag: str | None, ref: str | None, file: str | None) -> Path:
    _known(api, cat, area, tag)
    path = _target(api, cat, area, tag, file)
    kf = _file_at(cat, path)
    if kf is None or kf.area != area or (tag is None and not kf.common) or (
            tag is not None and not any(s.tag == tag for s in kf.sections)):
        raise api.EchoError(f"{path.relative_to(api.project.root).as_posix()} has no "
                            f"{'common text' if tag is None else f'tag {tag!r}'} of area {area!r}")
    if tag is None:
        kf.common = ""
    else:
        kf.sections = [s for s in kf.sections if s.tag != tag]
    if not kf.common and not kf.sections:
        files.remove(path, local_dir(api))
    else:
        _commit(api, cat, kf, knowledge.render(kf))
    records.apply_ref(api, ref, f"unset {area}" + (f" / {tag}" if tag else ""))
    return path


# areas and tags -----------------------------------------------------------------------------------------------------

def _entry(api, kind: str, name: str) -> Path:
    return local_dir(api) / DIRS[kind] / f"{name}.json"


def _local_only(api, d, kind: str, name: str) -> None:
    if not d.is_active(name):
        raise api.EchoError(f"unknown {kind} {name!r}")
    fid, _ = d.source(name)
    if not _is_local(fid):
        raise api.EchoError(f"{kind} {name!r} is {fid.split(':')[0]}'s: the project changes only its own")


def _description(api, text: str) -> str:
    text = " ".join(text.split())
    bad = dictionary.description_problem(text)
    if bad:
        raise api.EchoError(bad)
    return text


def add(api, cat, kind: str, name: str, description: str, ref: str | None) -> None:
    d = cat.areas if kind == "area" else cat.tags
    bad = dictionary.name_problem(name, kind)
    if bad:
        raise api.EchoError(bad)
    if d.is_active(name):
        raise api.EchoError(f"{kind} {name!r} already exists")
    up = dictionary.parent(name) if kind == "area" else None
    if up and not d.is_active(up):
        raise api.EchoError(f"area {name!r} needs its parent: add area {up!r} first")
    files.write(_entry(api, kind, name), json.dumps({"description": _description(api, description)}) + "\n")
    records.apply_ref(api, ref, f"{kind} add {name}")


def describe(api, cat, kind: str, name: str, description: str, ref: str | None) -> None:
    d = cat.areas if kind == "area" else cat.tags
    _local_only(api, d, kind, name)
    files.write(_entry(api, kind, name), json.dumps({"description": _description(api, description)}) + "\n")
    records.apply_ref(api, ref, f"{kind} describe {name}")


def remove(api, cat, kind: str, name: str, ref: str | None) -> list[str]:
    """An area goes with its subtree, a tag from every section; their local texts go too (git keeps them)."""
    d = cat.areas if kind == "area" else cat.tags
    _local_only(api, d, kind, name)
    gone = (d.subtree(name) if kind == "area" else []) + [name]
    foreign = [n for n in gone if not _is_local(d.source(n)[0])]
    if foreign:
        raise api.EchoError(f"area {name!r} has areas of other units under it: {', '.join(foreign)}")
    for kf in cat.files:
        if not _is_local(kf.fid):
            continue
        if kind == "area" and kf.area in gone:
            files.remove(kf.path, local_dir(api))
        elif kind == "tag" and any(s.tag == name for s in kf.sections):
            kf.sections = [s for s in kf.sections if s.tag != name]
            if kf.common or kf.sections:
                files.write(kf.path, knowledge.render(kf))
            else:
                files.remove(kf.path, local_dir(api))
    for n in gone:
        files.remove(_entry(api, kind, n), local_dir(api))
    records.apply_ref(api, ref, f"{kind} remove {name}")
    return gone
