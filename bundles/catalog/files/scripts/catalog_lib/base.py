import json

from echo_lib import source
from echo_lib.errors import EchoError
from .knowledge import knowledge_files, merged, parse_md
from echo_lib.project import ALL, write_text
from .validate import validate_files


def build(project) -> None:
    files = [parse_md(p) for p in knowledge_files(project)]
    errs = validate_files(project, files, files)
    if errs:
        raise EchoError("\n".join(errs))
    m = merged(files)
    if source.is_source(project.root):  # the mark of a local text is for the commit check, not for the agents
        m = {a: {"common": source.unmark(v["common"]), "tags": {t: source.unmark(x) for t, x in v["tags"].items()}}
             for a, v in m.items()}
    areas = {a: m.get(a, {"common": "", "tags": {}}) for a in [ALL, *project.areas().active]}
    write_text(project.base_path, json.dumps({"areas": areas}, ensure_ascii=False, indent=1) + "\n")


def _sources_mtime(project) -> int:
    paths = [project.areas_path, project.tags_path]
    for d in (project.areas_dir, project.tags_dir, project.knowledge_dir):
        if d.exists():
            paths.append(d)
            paths += [p for p in d.rglob("*")]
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
    if not areas and not tags:
        raise EchoError("give at least one --area or --tag")
    base = load(project)
    known_tags = project.tags()
    for t in tags:
        if not known_tags.is_active(t):
            raise EchoError(f"unknown tag {t!r}")
    for a in areas:
        if a == ALL or a not in base:
            raise EchoError(f"unknown area {a!r}")
    blocks, served, missing = [], [], []
    tree = project.areas()
    common = base[ALL]["common"]
    general = [(t, base[ALL]["tags"][t]) for t in tags if base[ALL]["tags"].get(t)]
    if common or general:  # area `*`: its common text goes to every task, a tag text to the tasks with that tag
        blocks.append("# any area\n" + (common + "\n" if common else "")
                      + "".join(f"\n## tag: {t}\n{text}\n" for t, text in general))
        served += ([[ALL, None]] if common else []) + [[ALL, t] for t, _ in general]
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
            elif not base[ALL]["tags"].get(t):
                missing.append([a, t])
        children = tree.children(a)
        if children:  # the agent goes down by calling prompt again with a child
            out += "\nchildren:\n" + "".join(f"- `{c}`: {tree.description(c)}\n" for c in children)
        blocks.append(out)
    if count:
        log_hit(project, areas, tags, served, missing)
    from .skills import prompt_block
    skill_block = prompt_block(project, areas, tags)
    if skill_block:
        blocks.append(skill_block)
    return "\n".join(blocks)
