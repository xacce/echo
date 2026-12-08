import re

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")  # one level of an area path; areas nest by dots
CYRILLIC_RE = re.compile("[Ѐ-ӿ]")


class EchoError(Exception):
    pass


def has_cyrillic(s: str) -> bool:
    return CYRILLIC_RE.search(s) is not None


def check_name(name: str, what: str) -> None:
    if has_cyrillic(name):
        raise EchoError(f"{what} name has cyrillic: {name!r}")
    if what == "area":
        if not all(SEGMENT_RE.match(seg) for seg in name.split(".")):
            raise EchoError(f"bad area name: {name!r} (dot-separated levels of letters, digits, _ and -)")
    elif what == "tag":
        if not SEGMENT_RE.match(name):
            raise EchoError(f"bad tag name: {name!r} (letters, digits, _ and -; tags do not nest)")
    elif not NAME_RE.match(name):
        raise EchoError(f"bad {what} name: {name!r}")
