"""Skills in the catalog: `_echo/skills/<name>/SKILL.md` (plus its own files), no size limit.

`_echo/skills.txt` binds a skill to an area and a tag, one per line: `NAME AREA TAG`; `*` means any. `prompt`
lists the skills whose binding matches the task's areas and tags; the agent reads the ones it needs.
"""
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from echo_lib.errors import EchoError, check_name
from echo_lib.gitinfo import head_sha_or_none as head_sha
from echo_lib.history import append_event
from echo_lib.project import ALL, write_text

FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(\n|\Z)", re.S)


@dataclass(frozen=True)
class Binding:
    skill: str
    area: str = ALL
    tag: str = ALL

    def line(self) -> str:
        return f"{self.skill} {self.area} {self.tag}"

    def matches(self, areas: list[str], tags: list[str]) -> bool:
        return (self.area == ALL or self.area in areas) and (self.tag == ALL or self.tag in tags)


def skills_dir(project) -> Path:
    return project.echo_dir / "skills"


def bindings_path(project) -> Path:
    return project.echo_dir / "skills.txt"


def skill_file(project, name: str) -> Path:
    return skills_dir(project) / name / "SKILL.md"


def names(project) -> list[str]:
    d = skills_dir(project)
    return sorted(p.name for p in d.iterdir() if (p / "SKILL.md").exists()) if d.exists() else []


def frontmatter(path: Path) -> dict[str, str]:
    m = FRONTMATTER_RE.match(path.read_text(encoding="utf-8-sig"))
    out = {}
    for line in (m.group(1).splitlines() if m else []):
        key, sep, value = line.partition(":")
        if sep and not line.startswith((" ", "\t")):
            out[key.strip()] = value.strip().strip("\"'")
    return out


def description(project, name: str) -> str:
    return frontmatter(skill_file(project, name)).get("description", "")


def parse_line(line: str) -> Binding:
    parts = line.split()
    if len(parts) != 3:
        raise EchoError(f"expected `NAME AREA TAG`, got {line!r}")
    return Binding(*parts)


def load(project) -> list[Binding]:
    p = bindings_path(project)
    if not p.exists():
        return []
    out = []
    for n, raw in enumerate(p.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw.strip()
        if line and not line.startswith("#"):
            try:
                out.append(parse_line(line))
            except EchoError as e:
                raise EchoError(f"_echo/skills.txt:{n}: {e}")
    return out


def save(project, bindings: list[Binding]) -> None:
    write_text(bindings_path(project), "".join(b.line() + "\n" for b in bindings))


def check(project, bd: Binding) -> list[str]:
    errs = []
    if bd.area == ALL and bd.tag == ALL:
        errs.append(f"skill {bd.skill}: bind it to an area, a tag or both")
    if not skill_file(project, bd.skill).exists():
        errs.append(f"skill {bd.skill}: no _echo/skills/{bd.skill}/SKILL.md")
    if bd.area != ALL and not project.areas().is_active(bd.area):
        errs.append(f"skill {bd.skill}: unknown area {bd.area!r}")
    if bd.tag != ALL and not project.tags().is_active(bd.tag):
        errs.append(f"skill {bd.skill}: unknown tag {bd.tag!r}")
    return errs


def validate(project) -> list[str]:
    try:
        bindings = load(project)
    except EchoError as e:
        return [str(e)]
    errs = [e for bd in bindings for e in check(project, bd)]
    for name in names(project):
        if not description(project, name):
            errs.append(f"skill {name}: SKILL.md has no description in its frontmatter")
    return errs


def bind(project, bd: Binding) -> bool:
    errs = check(project, bd)
    if errs:
        raise EchoError("\n".join(errs))
    bindings = load(project)
    if bd in bindings:
        return False
    save(project, bindings + [bd])
    append_event(project, "skill_bind", head_sha(project.root), binding=bd.line())
    return True


def unbind(project, bd: Binding) -> bool:
    bindings = load(project)
    if bd not in bindings:
        return False
    save(project, [b for b in bindings if b != bd])
    append_event(project, "skill_unbind", head_sha(project.root), binding=bd.line())
    return True


def add(project, src: Path) -> str:
    """Copies a skill folder (with SKILL.md) into the catalog; the folder name is the skill name."""
    src = Path(src)
    name = src.resolve().name
    check_name(name, "skill")
    if not (src / "SKILL.md").exists():
        raise EchoError(f"{src}: no SKILL.md")
    dst = skills_dir(project) / name
    if dst.exists():
        raise EchoError(f"skill {name!r} already exists")
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    if not description(project, name):
        shutil.rmtree(dst)
        raise EchoError(f"{src}/SKILL.md: no description in its frontmatter")
    append_event(project, "skill_add", head_sha(project.root), name=name)
    return name


def remove(project, name: str) -> None:
    dst = skills_dir(project) / name
    if not dst.exists():
        raise EchoError(f"unknown skill {name!r}")
    shutil.rmtree(dst)
    save(project, [b for b in load(project) if b.skill != name])
    append_event(project, "skill_remove", head_sha(project.root), name=name)


def served(project, areas: list[str], tags: list[str]) -> list[str]:
    return list(dict.fromkeys(bd.skill for bd in load(project)
                              if bd.matches(areas, tags) and skill_file(project, bd.skill).exists()))


def prompt_block(project, areas: list[str], tags: list[str]) -> str:
    found = served(project, areas, tags)
    if not found:
        return ""
    lines = [f"- `_echo/skills/{n}/SKILL.md`: {description(project, n)}" for n in found]
    return "# skills\nRead the ones that fit your task before you start it.\n" + "\n".join(lines) + "\n"
