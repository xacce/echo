"""One run's report: `report.md` for a person, `report.json` with the same content."""
import json
from pathlib import Path

MD, JSON = "report.md", "report.json"


def place(entry: dict) -> str:
    """An entry as `gates run` takes it: `path` or `path:FROM-TO,FROM-TO`."""
    lines = ",".join(f"{first}-{last}" for first, last in entry["ranges"] or ())
    return entry["path"] + (f":{lines}" if lines else "")


def headline(doc: dict) -> str:
    return (f"{doc['result']} (violations: {len(doc['violations'])}, not checked: {len(doc['unchecked'])}, "
            f"files: {len(doc['entries'])}, gates: {len(doc['validators'])})")


def _item(text: str) -> str:
    return "- " + text.strip().replace("\n", "\n  ")


def _section(title: str, items: list[str]) -> list[str]:
    return ["", f"## {title}", "", *(items or ["None."])]


def markdown(doc: dict) -> str:
    out = [f"# Gates: {headline(doc)}", "", f"Exit code {doc['exit']}."]
    if doc["only"] is not None:
        out[-1] += f" Only: {', '.join(doc['only'])}."
    out += _section("Violations", [
        _item(f"**{v['grade']}** `{v['path']}{'' if v['line'] is None else ':' + str(v['line'])}` {v['kind']} "
              f"({v['validator']}): {v['why']}") for v in doc["violations"]])
    out += _section("Not checked", [
        _item(f"{u['by']}{' ' + u['validator'] if u['validator'] else ''}"
              f"{' `' + u['path'] + '`' if u['path'] else ''}: {u['why']}") for u in doc["unchecked"]])
    out += _section("Gates", [_item(name) for name in doc["validators"]])
    out += _section("Files", [_item(f"`{place(e)}`") for e in doc["entries"]])
    return "\n".join(out) + "\n"


def clear(folder: Path) -> None:
    """The folder ready for a run: the report of an earlier one never stands for this one's."""
    folder.mkdir(parents=True, exist_ok=True)
    for name in (MD, JSON):
        (folder / name).unlink(missing_ok=True)


def write(folder: Path, doc: dict) -> tuple[Path, Path]:
    """Both files. A name that is not UTF-8 is written with its bytes escaped."""
    texts = {MD: markdown(doc), JSON: json.dumps(doc, ensure_ascii=False, indent=1) + "\n"}
    for name, text in texts.items():
        (folder / name).write_bytes(text.encode("utf-8", "backslashreplace"))
    return folder / MD, folder / JSON
