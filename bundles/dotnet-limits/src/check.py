"""A .NET project has at most max_lines lines of C#. A project is the folder with a .csproj plus its subfolders,
except those with their own .csproj and bin/ obj/ folders."""
from pathlib import PurePosixPath

from echo_ext.file_limits.lines import check_groups

SKIP = ("bin", "obj")
GUIDANCE = """\
A project is an area of responsibility with its own dependencies, not a folder that got full. Find out why it
grew. Code that belongs to another area: move it to the project that owns it. A part with its own reason to
change and a narrower set of dependencies: that part is a new project; name its responsibility and the
direction of its dependencies before you create it. Moving files out by size, or a Common/Shared/Utils project
that everything depends on, passes this check and makes the architecture worse. If you cannot justify a new
boundary, stop and tell the user: the code has outgrown its layout, and that is a design decision."""


def _check(api, staged: bool) -> None:
    projects = None

    def group_of(view, f):
        nonlocal projects
        if projects is None:
            projects = {str(PurePosixPath(x).parent): x for x in view.files if x.endswith(".csproj")}
        p = PurePosixPath(f)
        for parent in p.parents:
            if str(parent) in projects:
                return None if any(s in SKIP for s in p.relative_to(parent).parts[:-1]) else projects[str(parent)]
        return None

    check_groups(api, staged, group_of, ".cs", lambda k, n: f"project {k}: {n} lines of C#",
                 api.settings["max_lines"], GUIDANCE)


def staged(api, payload):
    _check(api, True)


def everything(api, payload):
    _check(api, False)
