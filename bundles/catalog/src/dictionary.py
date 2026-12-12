"""Areas and tags: the data points catalog:areas and catalog:tags. A unit's `areas/<name>.json` (`tags/...`) holds
`{"description": "..."}`; the project's own are in `_echo/local/areas|tags/`. A name given by two units, a bad name, a
description missing, too long or not English, an area whose parent is not there: problems of `check`."""
import json
import re
from pathlib import Path

ALL = "*"  # pseudo-area: texts that apply whatever the task's areas are
DESC_LIMIT = 50
SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")  # one level of an area; areas nest by dots
CYRILLIC = re.compile("[Ѐ-ӿ]")
DIRS = {"area": "areas", "tag": "tags"}


def parent(area: str) -> str | None:
    return area.rpartition(".")[0] or None


def name_problem(name: str, kind: str) -> str | None:
    if kind == "area":
        if not all(SEGMENT.match(s) for s in name.split(".")):
            return f"bad area name {name!r}: dot-separated levels of letters, digits, _ and -"
    elif not SEGMENT.match(name):
        return f"bad tag name {name!r}: letters, digits, _ and -; tags do not nest"
    return None


def description_problem(text: str) -> str | None:
    if not text:
        return "no description"
    if CYRILLIC.search(text):
        return "the description is not English"
    if len(text) > DESC_LIMIT:
        return f"description {len(text)} > {DESC_LIMIT} chars"
    return None


class Dictionary:
    """The areas or tags of the set: name -> (description, contribution id, file)."""

    def __init__(self, kind: str, entries: dict[str, tuple[str, str, Path]], problems: list[str]):
        self.kind, self.entries, self.problems = kind, entries, problems
        self.active = sorted(entries)

    def is_active(self, name: str) -> bool:
        return name in self.entries

    def description(self, name: str) -> str:
        return self.entries[name][0] if name in self.entries else ""

    def source(self, name: str) -> tuple[str, Path]:
        _, fid, path = self.entries[name]
        return fid, path

    def children(self, name: str) -> list[str]:
        return [a for a in self.active if parent(a) == name]

    def subtree(self, name: str) -> list[str]:
        """Descendants of `name`, deepest first."""
        return sorted((a for a in self.active if a.startswith(name + ".")), key=lambda a: -a.count("."))

    def roots(self) -> list[str]:
        """Areas whose parent is not there: the top of the tree (and orphans, a problem of `check`)."""
        return [a for a in self.active if parent(a) is None or parent(a) not in self.entries]


def load(api, kind: str) -> Dictionary:
    entries, problems = {}, []
    for fid, path in api.point(f"catalog:{DIRS[kind]}").files():
        rel = fid.split("/", 1)[1]
        if "/" in rel or not rel.endswith(".json"):
            problems.append(f"{fid}: a {kind} is a file <name>.json right in {DIRS[kind]}/")
            continue
        name = rel[:-len(".json")]
        bad = name_problem(name, kind)
        try:
            rec = json.loads(path.read_text(encoding="utf-8-sig"))
            desc = " ".join(str(rec["description"]).split()) if isinstance(rec, dict) else None
        except (ValueError, KeyError):
            desc = None
        if desc is None:
            problems.append(f"{fid}: expected {{\"description\": \"...\"}}")
            continue
        bad = bad or description_problem(desc)
        if bad:
            problems.append(f"{fid}: {bad}")
        if name in entries:
            problems.append(f"{kind} {name!r} is given by both {entries[name][1]} and {fid}: local disables one")
            continue
        entries[name] = (desc, fid, path)
    if kind == "area":
        problems += [f"area {a!r} ({entries[a][1]}) has no parent area {parent(a)!r}" for a in sorted(entries)
                     if parent(a) and parent(a) not in entries]
    return Dictionary(kind, entries, problems)
