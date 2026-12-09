import re
from dataclasses import dataclass, field
from pathlib import Path

HEADER_RE = re.compile(r"^#{1,6}\s+(.+?)\s*$")


@dataclass
class Section:
    tag: str
    line: int
    text: str


@dataclass
class KnowledgeFile:
    path: Path
    area: str
    area_line: int = 1
    common: str = ""
    sections: list[Section] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)


def read_md(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")


def parse_md(path: Path) -> KnowledgeFile:
    return parse_text(read_md(path), path)


def parse_text(text: str, path: Path) -> KnowledgeFile:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    area = lines[0].lstrip("#").strip() if lines else ""
    kf = KnowledgeFile(path=path, area=area, lines=lines)
    buf: list[str] = []
    current: Section | None = None

    def flush():
        text = "\n".join(buf).strip()
        if current is None:
            kf.common = text
        else:
            current.text = text

    for n, line in enumerate(lines[1:], 2):
        m = HEADER_RE.match(line)
        if m:
            flush()
            buf = []
            current = Section(m.group(1), n, "")
            kf.sections.append(current)
        else:
            buf.append(line)
    flush()
    return kf


def render_md(kf: KnowledgeFile) -> str:
    out = kf.area + "\n"
    if kf.common:
        out += "\n" + kf.common + "\n"
    for s in kf.sections:
        out += "\n## " + s.tag + "\n"
        if s.text:
            out += s.text + "\n"
    return out


COMMON = "_common"  # names start with a letter or digit: no tag is called so
ANY_DIR = "_all"


def section_path(project, area: str, tag: str | None) -> Path:
    """The project's own file of one section: `knowledge/AREA/TAG.md`, `knowledge/AREA/_common.md`; area `*` is
    `_all/`. One file per section: branches that change different sections never touch the same file."""
    return project.knowledge_dir / (ANY_DIR if area == "*" else area) / f"{tag or COMMON}.md"


def legacy_path(project, area: str) -> Path:
    """Where `set` wrote every section of an area before one file per section; `layout` splits it."""
    return project.knowledge_dir / ("_all.md" if area == "*" else f"{area}.md")


def knowledge_files(project) -> list[Path]:
    if not project.knowledge_dir.exists():
        return []
    return sorted(project.knowledge_dir.rglob("*.md"), key=lambda p: p.as_posix())


def merged(files: list[KnowledgeFile]) -> dict:
    areas: dict = {}
    for kf in files:
        a = areas.setdefault(kf.area, {"common": [], "tags": {}})
        if kf.common:
            a["common"].append(kf.common)
        for s in kf.sections:
            parts = a["tags"].setdefault(s.tag, [])
            if s.text:
                parts.append(s.text)
    return {
        # several files (authors) of one area: their texts in file-name order, a blank line between
        area: {"common": "\n\n".join(v["common"]), "tags": {t: "\n\n".join(p) for t, p in v["tags"].items()}}
        for area, v in areas.items()
    }
