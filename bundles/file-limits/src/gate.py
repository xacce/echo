"""`file-limits gate`: what the script validator max-file-lines runs. The limit and extensions are the checks' own."""
from .check import GUIDANCE
from .lines import View, gate_input, violation


def run(api, argv) -> int:
    given = gate_input()
    limit = api.settings["max_lines"]
    exts = tuple(e.lower() for e in api.settings["extensions"])
    view = View(api.project.root, False, given["all_files"])
    for entry in given["entries"]:
        f = entry["path"]
        if f.lower().endswith(exts) and (n := view.lines(f)) > limit:
            violation(f, "file-lines", f"{n} lines, limit {limit}", GUIDANCE)
    return 0
