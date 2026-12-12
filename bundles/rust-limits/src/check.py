"""A Rust crate has at most max_lines lines of Rust in src/. A crate is a folder with a Cargo.toml."""
from pathlib import PurePosixPath

from echo_ext.file_limits.lines import check_groups

GUIDANCE = """\
A crate is an area of responsibility with its own dependencies, not a folder that got full. Find out why it
grew. Code that belongs to another area: move it to the crate that owns it. A part with its own reason to change
and a narrower set of dependencies: that part is a new crate; name its responsibility and the direction of its
dependencies before you create it. Moving modules out by size, or a common/shared/utils crate that everything
depends on, passes this check and makes the architecture worse. If you cannot justify a new boundary, stop and
tell the user: the code has outgrown its layout, and that is a design decision."""


def _check(api, staged: bool) -> None:
    crates = None

    def group_of(view, f):
        nonlocal crates
        if crates is None:
            crates = {str(PurePosixPath(x).parent) for x in view.files if PurePosixPath(x).name == "Cargo.toml"}
        p = PurePosixPath(f)
        for parent in p.parents:
            if str(parent) in crates:
                return str(parent) if p.relative_to(parent).parts[0] == "src" else None
        return None

    check_groups(api, staged, group_of, ".rs", lambda k, n: f"crate {k}: {n} lines in src/",
                 api.settings["max_lines"], GUIDANCE)


def staged(api, payload):
    _check(api, True)


def everything(api, payload):
    _check(api, False)
