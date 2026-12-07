"""A .NET project (.csproj) has at most LIMIT lines of C# in total.

usage: max_assembly_lines_csproj.py LIMIT [--all]
A project is the folder with a .csproj plus its subfolders, except those with their own .csproj and
bin/ obj/ folders. Checks the projects touched by the staged .cs files; --all checks every project.
Tracked files only.
"""
import argparse
import subprocess
import sys
from collections import defaultdict
from pathlib import Path, PurePosixPath

SKIP = ("bin", "obj")
GUIDANCE = """\
A project is an area of responsibility with its own dependencies, not a folder that got full. Find out why it
grew. Code that belongs to another area: move it to the project that owns it. A part with its own reason to
change and a narrower set of dependencies: that part is a new project; name its responsibility and the
direction of its dependencies before you create it. Moving files out by size, or a Common/Shared/Utils project
that everything depends on, passes this check and makes the architecture worse. If you cannot justify a new
boundary, stop and tell the user: the code has outgrown its layout, and that is a design decision."""


def git_files(*cmd: str) -> list[str]:
    r = subprocess.run(["git", *cmd, "-z"], capture_output=True, check=True)
    return [f for f in r.stdout.decode("utf-8").split("\0") if f]


def count_lines(path: Path) -> int:
    data = path.read_bytes()
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def project_of(f: str, projects: dict[str, str]) -> str | None:
    p = PurePosixPath(f)
    for parent in p.parents:
        if str(parent) in projects:
            inner = p.relative_to(parent).parts[:-1]
            return None if any(s in SKIP for s in inner) else projects[str(parent)]
    return None


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("limit", type=int)
    p.add_argument("--all", action="store_true")
    args, _ = p.parse_known_args()
    tracked = git_files("ls-files")
    projects = {str(PurePosixPath(f).parent): f for f in tracked if f.endswith(".csproj")}
    totals: dict[str, int] = defaultdict(int)
    for f in tracked:
        if f.endswith(".cs") and Path(f).is_file():
            proj = project_of(f, projects)
            if proj:
                totals[proj] += count_lines(Path(f))
    if args.all:
        wanted = set(totals)
    else:
        staged = git_files("diff", "--cached", "--name-only", "--diff-filter=ACMR")
        wanted = {project_of(f, projects) for f in staged if f.endswith(".cs")} - {None}
    errors = [f"project {proj}: {totals[proj]} lines of C#, limit {args.limit}"
              for proj in sorted(wanted) if totals[proj] > args.limit]
    print("\n".join(errors + ["", GUIDANCE]) if errors else "")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
