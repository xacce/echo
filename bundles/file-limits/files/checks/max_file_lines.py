"""A source file has at most LIMIT lines.

usage: max_file_lines.py LIMIT [--all] [--ext .cs,.py]
Checks the files staged for commit (added, copied, modified, renamed); --all checks every tracked file.
Only source files count (--ext overrides the list).
"""
import argparse
import subprocess
import sys
from pathlib import Path

EXTENSIONS = (".cs", ".rs", ".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".java", ".kt", ".swift", ".c", ".h",
              ".cpp", ".hpp", ".cc", ".m", ".mm", ".lua", ".shader", ".hlsl", ".cginc", ".compute", ".gd", ".rb", ".php")
GUIDANCE = """\
A file this long usually holds more than one responsibility. Before you cut it, name the responsibilities it
holds today and decide which one owns which code. Split along those boundaries, so that every new file's name
says what it is responsible for. Often the file grew because code that belongs elsewhere was added to it: move
that code to its owner. Cutting by size (Part1/Part2, *Helpers, *Utils, moving the bottom half out) passes this
check and keeps the problem. If you cannot name a boundary, stop and tell the user why the file is this big."""


def git_files(staged: bool) -> list[str]:
    cmd = ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"] if staged else ["git", "ls-files", "-z"]
    r = subprocess.run(cmd, capture_output=True, check=True)
    return [f for f in r.stdout.decode("utf-8").split("\0") if f]


def count_lines(path: Path) -> int:
    data = path.read_bytes()
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("limit", type=int)
    p.add_argument("--all", action="store_true")
    p.add_argument("--ext", help="comma-separated extensions")
    args, _ = p.parse_known_args()
    exts = tuple(e.strip().lower() for e in args.ext.split(",")) if args.ext else EXTENSIONS
    errors = []
    for f in git_files(staged=not args.all):
        path = Path(f)
        if path.suffix.lower() in exts and path.is_file():
            n = count_lines(path)
            if n > args.limit:
                errors.append(f"{f}: {n} lines, limit {args.limit}")
    print("\n".join(errors + ["", GUIDANCE]) if errors else "")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
