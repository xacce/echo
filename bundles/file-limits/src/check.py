"""A source file has at most max_lines lines (settings: max_lines, extensions)."""
from echo_ext.file_limits.lines import View, refuse

GUIDANCE = """\
A file this long usually holds more than one responsibility. Before you cut it, name the responsibilities it
holds today and decide which one owns which code. Split along those boundaries, so that every new file's name
says what it is responsible for. Often the file grew because code that belongs elsewhere was added to it: move
that code to its owner. Cutting by size (Part1/Part2, *Helpers, *Utils, moving the bottom half out) passes this
check and keeps the problem. If you cannot name a boundary, stop and tell the user why the file is this big."""


def _check(api, staged: bool) -> None:
    limit = api.settings["max_lines"]
    exts = tuple(e.lower() for e in api.settings["extensions"])
    view = View(api.project.root, staged)
    try:
        errors = []
        for f in view.files:
            if f.lower().endswith(exts) and view.touched(f):
                n = view.lines(f)
                if n > limit:
                    errors.append(f"{f}: {n} lines, limit {limit}")
    finally:
        view.close()
    refuse(api, errors, GUIDANCE)


def staged(api, payload):
    _check(api, True)


def everything(api, payload):
    _check(api, False)
