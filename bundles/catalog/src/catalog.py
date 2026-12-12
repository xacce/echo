"""The catalog of a set: areas, tags and knowledge of every unit, checked and merged; what `prompt` serves."""
from . import dictionary, knowledge, skills
from .dictionary import ALL, CYRILLIC


def count(text: str) -> int:
    return sum(1 for line in text.split("\n") if line.strip())


class Catalog:
    def __init__(self, api):
        self.api = api
        self.areas = dictionary.load(api, "area")
        self.tags = dictionary.load(api, "tag")
        self.files = knowledge.files(api)
        self.merged = knowledge.merged(self.files)
        self.max_lines = api.settings["max_lines"]
        self.max_width = api.settings["max_width"]

    def area(self, name: str) -> dict:
        return self.merged.get(name, {"common": "", "tags": {}})

    def text(self, area: str, tag: str | None) -> str:
        """The served text of one section: the area's common text (tag None) or one tag's, every unit's joined."""
        v = self.area(area)
        return v["common"] if tag is None else v["tags"].get(tag, "")

    # checks ---------------------------------------------------------------------------------------------------------

    def file_problems(self, kf: knowledge.KnowledgeFile) -> list[str]:
        errs = []
        if kf.area != ALL and not self.areas.is_active(kf.area):
            errs.append(f"{kf.where(kf.area_line)}: unknown area {kf.area!r}")
        seen = set()
        for s in kf.sections:
            if not self.tags.is_active(s.tag):
                errs.append(f"{kf.where(s.line)}: unknown tag {s.tag!r}")
            if s.tag in seen:
                errs.append(f"{kf.where(s.line)}: tag {s.tag!r} twice")
            seen.add(s.tag)
        for n, line in enumerate(kf.lines, 1):
            if CYRILLIC.search(line):
                errs.append(f"{kf.where(n)}: knowledge is English only")
            if len(line) > self.max_width:
                errs.append(f"{kf.where(n)}: {len(line)} chars > {self.max_width}")
        return errs

    def limit_problems(self, merged: dict | None = None) -> list[str]:
        """What one area and one tag serve (the area's common text + the tag's text) is at most max_lines non-blank
        lines: more needs the user's decision (children of the area, another tag, or the setting)."""
        errs = []
        for area, v in (self.merged if merged is None else merged).items():
            common = count(v["common"])
            if common > self.max_lines:
                errs.append(f"area {area}, common text: {common} lines > {self.max_lines}")
                continue
            for tag, text in v["tags"].items():
                n = common + count(text)
                if n > self.max_lines:
                    errs.append(f"area {area}, tag {tag} (common text + tag text): {n} lines > {self.max_lines}")
        return errs

    def problems(self) -> list[str]:
        errs = self.areas.problems + self.tags.problems
        for kf in self.files:
            errs += self.file_problems(kf)
        return errs + self.limit_problems() + skills.problems(self)

    # prompt ---------------------------------------------------------------------------------------------------------

    def prompt(self, areas: list[str], tags: list[str]) -> tuple[str, list, list]:
        """(text, served sections, requested sections with no text)."""
        if not areas and not tags:
            raise self.api.EchoError("give at least one --area or --tag")
        for t in tags:
            if not self.tags.is_active(t):
                raise self.api.EchoError(f"unknown tag {t!r}")
        for a in areas:
            if not self.areas.is_active(a):
                raise self.api.EchoError(f"unknown area {a!r}")
        blocks, served, missing = [], [], []
        anywhere = self.area(ALL)
        general = [(t, anywhere["tags"][t]) for t in tags if anywhere["tags"].get(t)]
        if anywhere["common"] or general:
            blocks.append("# any area\n" + (anywhere["common"] + "\n" if anywhere["common"] else "")
                          + "".join(f"\n## tag: {t}\n{text}\n" for t, text in general))
            served += ([[ALL, None]] if anywhere["common"] else []) + [[ALL, t] for t, _ in general]
        for a in areas:
            v = self.area(a)
            out = f"# area: {a}\n"
            if v["common"]:
                out += v["common"] + "\n"
                served.append([a, None])
            for t in tags:
                if v["tags"].get(t):
                    out += f"\n## tag: {t}\n{v['tags'][t]}\n"
                    served.append([a, t])
                elif not anywhere["tags"].get(t):
                    missing.append([a, t])
            children = self.areas.children(a)
            if children:
                out += "\nchildren:\n" + "".join(f"- `{c}`: {self.areas.description(c)}\n" for c in children)
            blocks.append(out)
        block = skills.prompt_block(self, areas, tags)
        if block:
            blocks.append(block)
        return "\n".join(blocks), served, missing

    def sections(self) -> list[tuple[str, str | None, str]]:
        """(area, tag or None for the common text, text) of every non-empty section, in index order."""
        out = []
        for a in [ALL, *self.areas.active]:
            v = self.area(a)
            if v["common"]:
                out.append((a, None, v["common"]))
            out += [(a, t, v["tags"][t]) for t in self.tags.active if v["tags"].get(t)]
        return out
