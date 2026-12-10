"""echo's own source repo: a rule for agents working on echo belongs in bundles/, not in this repo's knowledge."""
from pathlib import Path

from .errors import EchoError

LOCAL = "[local]"  # starts every line of a knowledge text that is a fact about this repository only


def is_source(root: Path) -> bool:
    """echo.py, bundles/ and the check `checks/echo_source.py` (of `_echo/`) are all here."""
    return ((root / "echo.py").is_file() and (root / "bundles").is_dir()
            and (root / "_echo" / "checks" / "echo_source.py").is_file())


def is_local(line: str) -> bool:
    return line.lstrip().startswith(LOCAL)


def mark_local(text: str) -> str:
    """Every non-empty line carries the mark: the check judges the added lines one by one. The mark goes before
    the line's own indentation, which stays."""
    return "\n".join(l if not l.strip() or is_local(l) else f"{LOCAL} {l.rstrip()}" for l in text.strip("\n").split("\n"))


def unmarked_line(line: str) -> str:
    """The line without its mark and the one space after it (the rest, indentation included, as it was)."""
    if not is_local(line):
        return line
    rest = line.lstrip()[len(LOCAL):]
    return rest[1:] if rest.startswith(" ") else rest


def unmark(text: str) -> str:
    """The text as agents read it: the mark is a flag for the check, not part of the knowledge."""
    return "\n".join(unmarked_line(l) for l in text.split("\n"))


def text_for(root: Path, text: str, local: bool) -> str:
    """The text `set` stores. In echo's source repo only a local one (`--local`, marked) is allowed; elsewhere the
    flag changes nothing."""
    if not is_source(root):
        return text
    if not local:
        raise EchoError("this is echo's own source: a rule for agents working on echo goes into bundles/ "
                        "(a bundle's knowledge, with a version bump and a migration), not into this repo's "
                        "_echo/knowledge. A fact about this repository only: add --local.")
    return mark_local(text)
