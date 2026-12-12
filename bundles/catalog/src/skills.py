"""Skills the catalog serves by area and tag: every unit's `catalog-skills/<name>/SKILL.md` (and its files), not
loaded into the agent's context; `prompt` names the ones whose binding (catalog:bindings, `{"skill", "area",
"tag"}`, `*` = any) matches the task, and the agent reads those it needs."""
import re
from pathlib import Path

from .dictionary import ALL

FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*(\n|\Z)", re.S)


def frontmatter(path: Path) -> dict[str, str]:
    m = FRONTMATTER.match(path.read_text(encoding="utf-8-sig"))
    out = {}
    for line in (m.group(1).splitlines() if m else []):
        key, sep, value = line.partition(":")
        if sep and not line.startswith((" ", "\t")):
            out[key.strip()] = value.strip().strip("\"'")
    return out


def found(api) -> tuple[dict[str, tuple[str, Path]], list[str]]:
    """{skill name: (unit, SKILL.md)}, problems."""
    out, problems = {}, []
    for fid, p in api.point("catalog:skills").files():
        unit, rel = fid.split(":", 1)[0], fid.split("/", 1)[1]
        if rel.count("/") != 1 or not rel.endswith("/SKILL.md"):
            continue
        name = rel.split("/")[0]
        if name in out:
            problems.append(f"skill {name!r} is given by both {out[name][0]} and {unit}: local disables one")
            continue
        out[name] = (unit, p)
    return out, problems


def bindings(api) -> list[tuple[str, dict]]:
    return api.point("catalog:bindings").values()


def problems(cat) -> list[str]:
    have, errs = found(cat.api)
    for name, (unit, p) in sorted(have.items()):
        if not frontmatter(p).get("description"):
            errs.append(f"skill {name} ({unit}): SKILL.md has no description in its frontmatter")
    for cid, b in bindings(cat.api):
        if b["area"] == ALL and b["tag"] == ALL:
            errs.append(f"{cid}: bind skill {b['skill']} to an area, a tag or both")
        if b["skill"] not in have:
            errs.append(f"{cid}: no skill {b['skill']!r}")
        if b["area"] != ALL and not cat.areas.is_active(b["area"]):
            errs.append(f"{cid}: unknown area {b['area']!r}")
        if b["tag"] != ALL and not cat.tags.is_active(b["tag"]):
            errs.append(f"{cid}: unknown tag {b['tag']!r}")
    return errs


def shown(api, p: Path) -> str:
    try:
        return p.relative_to(api.project.root).as_posix()
    except ValueError:
        return p.as_posix()


def prompt_block(cat, areas: list[str], tags: list[str]) -> str:
    have, _ = found(cat.api)
    names = list(dict.fromkeys(b["skill"] for _, b in bindings(cat.api)
                               if (b["area"] == ALL or b["area"] in areas) and (b["tag"] == ALL or b["tag"] in tags)
                               and b["skill"] in have))
    if not names:
        return ""
    lines = [f"- `{shown(cat.api, have[n][1])}`: {frontmatter(have[n][1]).get('description', '')}" for n in names]
    return "# skills\nRead the ones that fit your task before you start it.\n" + "\n".join(lines) + "\n"


def listing(api) -> list[str]:
    have, _ = found(api)
    bound = bindings(api)
    out = []
    for name, (unit, p) in sorted(have.items()):
        where = ", ".join(f"{b['area']}/{b['tag']}" for _, b in bound if b["skill"] == name) or "not bound"
        out.append(f"{name} ({unit})  [{where}]  {frontmatter(p).get('description', '')}")
    return out
