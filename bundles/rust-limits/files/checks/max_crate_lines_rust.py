"""A Rust crate has at most LIMIT lines of Rust in src/.

usage: max_crate_lines_rust.py LIMIT [--all]
A crate is a folder with a Cargo.toml; its lines are the .rs files under its src/.
Checks the crates touched by the staged .rs files; --all checks every crate. Tracked files only.
"""
import argparse
import subprocess
import sys
from collections import defaultdict
from pathlib import Path, PurePosixPath

GUIDANCE = """\
A crate is an area of responsibility with its own dependencies, not a folder that got full. Find out why it
grew. Code that belongs to another area: move it to the crate that owns it. A part with its own reason to change
and a narrower set of dependencies: that part is a new crate; name its responsibility and the direction of its
dependencies before you create it. Moving modules out by size, or a common/shared/utils crate that everything
depends on, passes this check and makes the architecture worse. If you cannot justify a new boundary, stop and
tell the user: the code has outgrown its layout, and that is a design decision."""

def git_files(*cmd: str) -> list[str]:
    r = subprocess.run(["git", *cmd, "-z"], capture_output=True, check=True)
    return [f for f in r.stdout.decode("utf-8").split("\0") if f]


def count_lines(path: Path) -> int:
    data = path.read_bytes()
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def crate_of(f: str, crates: set[str]) -> str | None:
    p = PurePosixPath(f)
    for parent in p.parents:
        if str(parent) in crates:
            return str(parent) if p.relative_to(parent).parts[0] == "src" else None
    return None


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("limit", type=int)
    p.add_argument("--all", action="store_true")
    args, _ = p.parse_known_args()
    tracked = git_files("ls-files")
    crates = {str(PurePosixPath(f).parent) for f in tracked if PurePosixPath(f).name == "Cargo.toml"}
    totals: dict[str, int] = defaultdict(int)
    for f in tracked:
        if f.endswith(".rs") and Path(f).is_file():
            crate = crate_of(f, crates)
            if crate:
                totals[crate] += count_lines(Path(f))
    if args.all:
        wanted = set(totals)
    else:
        staged = git_files("diff", "--cached", "--name-only", "--diff-filter=ACMR")
        wanted = {crate_of(f, crates) for f in staged if f.endswith(".rs")} - {None}
    errors = [f"crate {crate}: {totals[crate]} lines in src/, limit {args.limit}"
              for crate in sorted(wanted) if totals[crate] > args.limit]
    print("\n".join(errors + ["", GUIDANCE]) if errors else "")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
