"""Knowledge files: the data point catalog:knowledge. A file's first line is its area (`*`: any area); the text
before the first header is the area's common text, a `## <tag>` section the tag's text. Several files of an area
are served together, in the point's order (units by dependency, local last; a unit's files by path)."""
import re
from dataclasses import dataclass, field
from pathlib import Path

HEADER = re.compile(r"^#{1,6}\s+(.+?)\s*$")


@dataclass
class Section:
    tag: str
    line: int
    text: str


@dataclass
class KnowledgeFile:
    path: Path
    area: str
    fid: str = ""
    area_line: int = 1
    common: str = ""
    sections: list[Section] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)

    def where(self, line: int) -> str:
        return f"{self.fid or self.path}:{line}"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")


def parse(text: str, path: Path, fid: str = "") -> KnowledgeFile:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    kf = KnowledgeFile(path=path, area=lines[0].lstrip("#").strip() if lines else "", fid=fid, lines=lines)
    buf: list[str] = []
    current: Section | None = None

    def flush():
        body = "\n".join(buf).strip()
        if current is None:
            kf.common = body
        else:
            current.text = body

    for n, line in enumerate(lines[1:], 2):
        m = HEADER.match(line)
        if m:
            flush()
            buf = []
            current = Section(m.group(1), n, "")
            kf.sections.append(current)
        else:
            buf.append(line)
    flush()
    return kf


def text_of(kf: KnowledgeFile, tag: str | None) -> str:
    """The file's common text (tag None) or one tag's text; "" when it has none."""
    if tag is None:
        return kf.common
    return next((s.text for s in kf.sections if s.tag == tag), "")


def render(kf: KnowledgeFile) -> str:
    out = kf.area + "\n"
    if kf.common:
        out += "\n" + kf.common + "\n"
    for s in kf.sections:
        out += "\n## " + s.tag + "\n" + (s.text + "\n" if s.text else "")
    return out


def files(api) -> list[KnowledgeFile]:
    return [parse(read(p), p, fid) for fid, p in api.point("catalog:knowledge").files()]


def merged(kfs: list[KnowledgeFile]) -> dict:
    """{area: {"common": text, "tags": {tag: text}}}: the texts of an area's files joined by a blank line."""
    areas: dict = {}
    for kf in kfs:
        a = areas.setdefault(kf.area, {"common": [], "tags": {}})
        if kf.common:
            a["common"].append(kf.common)
        for s in kf.sections:
            parts = a["tags"].setdefault(s.tag, [])
            if s.text:
                parts.append(s.text)
    return {area: {"common": "\n\n".join(v["common"]), "tags": {t: "\n\n".join(p) for t, p in v["tags"].items()}}
            for area, v in areas.items()}
