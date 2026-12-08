from pathlib import Path

from echo_lib.errors import EchoError, has_cyrillic
from .knowledge import KnowledgeFile, knowledge_files, merged, parse_md
from echo_lib.project import ALL

COMMON_LIMIT = 100
TAG_LIMIT = 500


def _where(project, path: Path, line: int) -> str:
    try:
        shown = path.resolve().relative_to(project.root.resolve()).as_posix()
    except ValueError:
        shown = str(path)
    return f"{shown}:{line}"


def check_file(project, kf: KnowledgeFile, areas, tags) -> list[str]:
    errs = []
    if kf.area == ALL:
        if kf.common:
            errs.append(f"{_where(project, kf.path, kf.area_line)}: area {ALL!r} has tag texts only")
    elif not areas.is_active(kf.area):
        errs.append(f"{_where(project, kf.path, kf.area_line)}: unknown area {kf.area!r}")
    seen = set()
    for s in kf.sections:
        if not tags.is_active(s.tag):
            errs.append(f"{_where(project, kf.path, s.line)}: unknown tag {s.tag!r}")
        if s.tag in seen:
            errs.append(f"{_where(project, kf.path, s.line)}: duplicate tag {s.tag!r}")
        seen.add(s.tag)
    for n, line in enumerate(kf.lines, 1):
        if has_cyrillic(line):
            errs.append(f"{_where(project, kf.path, n)}: cyrillic is not allowed")
    return errs


def check_limits(merged_areas: dict, only: set[str] | None = None) -> list[str]:
    errs = []
    for area, v in merged_areas.items():
        if area == ALL or only is not None and area not in only:
            continue
        if len(v["common"]) > COMMON_LIMIT:
            errs.append(f"common description of area {area}: {len(v['common'])} > {COMMON_LIMIT}")
        for tag, text in v["tags"].items():
            if len(text) > TAG_LIMIT:
                errs.append(f"tag {tag} in area {area}: {len(text)} > {TAG_LIMIT}")
    return errs


def validate_files(project, files: list[KnowledgeFile], checked: list[KnowledgeFile]) -> list[str]:
    """`files` = every knowledge file (for limits), `checked` = files whose own content is checked."""
    try:
        areas, tags = project.areas(), project.tags()
    except EchoError as e:
        return [str(e)]
    errs = []
    for kf in checked:
        errs += check_file(project, kf, areas, tags)
        if kf.area == ALL:  # area * gathers texts from many files (bundles, the project): each is limited alone
            errs += [f"{_where(project, kf.path, s.line)}: tag {s.tag}: {len(s.text)} > {TAG_LIMIT}"
                     for s in kf.sections if len(s.text) > TAG_LIMIT]
    errs += check_limits(merged(files), {kf.area for kf in checked})
    return errs


def validate(project, paths: list[Path] | None = None) -> list[str]:
    all_files = [parse_md(p) for p in knowledge_files(project)]
    if paths is None:
        checked = all_files
    else:
        wanted = {Path(p).resolve() for p in paths}
        checked = [kf for kf in all_files if kf.path.resolve() in wanted]
        missing = wanted - {kf.path.resolve() for kf in checked}
        for p in sorted(missing):
            if not p.exists():
                return [f"{p}: file not found"]
            kf = parse_md(p)
            checked.append(kf)
            all_files.append(kf)
    errs = validate_files(project, all_files, checked)
    if paths is None:
        from .skills import validate as validate_skills
        errs += validate_skills(project)
    return errs
