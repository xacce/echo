import json

from .errors import EchoError
from .knowledge import knowledge_files, merged, parse_md
from .project import write_text
from .validate import validate_files


def build(project) -> None:
    files = [parse_md(p) for p in knowledge_files(project)]
    errs = validate_files(project, files, files)
    if errs:
        raise EchoError("\n".join(errs))
    m = merged(files)
    areas = {a: m.get(a, {"common": "", "tags": {}}) for a in project.areas().active}
    write_text(project.base_path, json.dumps({"areas": areas}, ensure_ascii=False, indent=1) + "\n")


def _sources_mtime(project) -> int:
    paths = [project.areas_path, project.tags_path]
    if project.knowledge_dir.exists():
        paths.append(project.knowledge_dir)
        paths += [p for p in project.knowledge_dir.rglob("*")]
    return max((p.stat().st_mtime_ns for p in paths if p.exists()), default=0)


def is_stale(project) -> bool:
    if not project.base_path.exists():
        return True
    return project.base_path.stat().st_mtime_ns < _sources_mtime(project)


def load(project) -> dict:
    if is_stale(project):
        build(project)
    return json.loads(project.base_path.read_text(encoding="utf-8"))["areas"]


def prompt(project, areas: list[str], tags: list[str], count: bool = True) -> str:
    from .stats import log_hit
    base = load(project)
    known_tags = project.tags()
    for t in tags:
        if not known_tags.is_active(t):
            raise EchoError(f"unknown tag {t!r}")
    for a in areas:
        if a not in base:
            raise EchoError(f"unknown area {a!r}")
    blocks, served, missing = [], [], []
    for a in areas:
        out = f"# area: {a}\n"
        if base[a]["common"]:
            out += base[a]["common"] + "\n"
            served.append([a, None])
        for t in tags:
            text = base[a]["tags"].get(t)
            if text:
                out += f"\n## tag: {t}\n{text}\n"
                served.append([a, t])
            else:
                missing.append([a, t])
        blocks.append(out)
    if count:
        log_hit(project, areas, tags, served, missing)
    return "\n".join(blocks)
