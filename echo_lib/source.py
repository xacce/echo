"""echo's own source repo: a rule for agents working on echo belongs in bundles/, not in this repo's knowledge."""
from pathlib import Path

from .errors import EchoError

LOCAL = "[local]"  # the first words of a knowledge text that is a fact about this repository only


def is_source(root: Path) -> bool:
    """echo.py, bundles/ and the check `checks/echo_source.py` (of `_echo/`) are all here."""
    return ((root / "echo.py").is_file() and (root / "bundles").is_dir()
            and (root / "_echo" / "checks" / "echo_source.py").is_file())


def is_local(text: str) -> bool:
    return text.lstrip().startswith(LOCAL)


def mark_local(text: str) -> str:
    text = text.strip()
    return text if is_local(text) else f"{LOCAL} {text}"


def text_for(root: Path, text: str, local: bool) -> str:
    """The text to store. In echo's source repo only a local one (`--local`, marked) is allowed; elsewhere the
    flag changes nothing."""
    if not is_source(root):
        return text
    if not local:
        raise EchoError("this is echo's own source: a rule for agents working on echo goes into bundles/ "
                        "(a bundle's knowledge, with a version bump and a migration), not into this repo's "
                        "_echo/knowledge. A fact about this repository only: add --local.")
    return mark_local(text)
