"""How much knowledge one agent may get: what `prompt` serves for one (area, tag), the area's common text plus
the tag's text from every file of the area, is at most LINES non-blank lines of at most WIDTH chars each.
More is not cut or refused silently: it needs the user's decision."""
from echo_lib import source
from echo_lib.project import ALL

LINES = 200
WIDTH = 500


def count(text: str) -> int:
    return sum(1 for line in text.split("\n") if line.strip())


def _over(what: str, n: int) -> str:
    return f"{what}: {n} lines > {LINES}: needs the user's decision"


def problems(merged_areas: dict, only: set[str] | None = None) -> list[str]:
    """`merged_areas` as `knowledge.merged` returns it; `only` limits the check to these areas."""
    errs = []
    for area, v in merged_areas.items():
        if only is not None and area not in only:
            continue
        common = count(v["common"])
        if common > LINES:
            errs.append(_over(f"area {area}, common text", common))
        for tag, text in v["tags"].items():
            n = common + count(text)
            if n > LINES and common <= LINES:
                errs.append(_over(f"area {area}, tag {tag} (common text + tag text)", n))
    return errs


def line_problems(where: str, lines: list[str], first: int = 1) -> list[str]:
    """Lines longer than WIDTH (a local mark, `[local]`, does not count); `where` is the file, `first` the number
    of `lines[0]`."""
    return [f"{where}:{n}: {len(source.unmarked_line(line))} chars > {WIDTH}" for n, line in enumerate(lines, first)
            if len(source.unmarked_line(line)) > WIDTH]
