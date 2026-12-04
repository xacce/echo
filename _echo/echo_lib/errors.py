import re

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
CYRILLIC_RE = re.compile("[Ѐ-ӿ]")


class EchoError(Exception):
    pass


def has_cyrillic(s: str) -> bool:
    return CYRILLIC_RE.search(s) is not None


def check_name(name: str, what: str) -> None:
    if has_cyrillic(name):
        raise EchoError(f"{what} name has cyrillic: {name!r}")
    if not NAME_RE.match(name):
        raise EchoError(f"bad {what} name: {name!r}")
