"""A Unity assembly has at most LIMIT lines of C# in total.

usage: max_assembly_lines_unity.py LIMIT [--all]
An assembly is a folder with an .asmdef plus its subfolders, except those with their own .asmdef / .asmref
(an .asmref folder belongs to the referenced assembly). C# outside any .asmdef goes to Assembly-CSharp,
-Editor for files under an Editor folder, -firstpass under Plugins / Standard Assets.
Checks the assemblies touched by the staged .cs files; --all checks every assembly. Tracked files only.
"""
import argparse
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import PurePosixPath, Path

FIRSTPASS = ("Plugins", "Standard Assets", "Pro Standard Assets")
GUIDANCE = """\
An assembly is an area of responsibility with its own dependencies, not a folder that got full. Find out why it
grew. Code that belongs to another area: move it to the assembly that owns it. A part with its own reason to
change and a narrower set of dependencies: that part is a new assembly; name its responsibility and the
direction of its references before you create its .asmdef. Moving files out by size, or a Common/Shared/Utils
assembly that everything references, passes this check and makes the architecture worse. If you cannot justify
a new boundary, stop and tell the user: the code has outgrown its layout, and that is a design decision."""


def git_files(*cmd: str) -> list[str]:
    r = subprocess.run(["git", *cmd, "-z"], capture_output=True, check=True)
    return [f for f in r.stdout.decode("utf-8").split("\0") if f]


def count_lines(path: Path) -> int:
    data = path.read_bytes()
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def read_json(path: str) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def guid_of(path: str) -> str:
    try:
        m = re.search(r"^guid:\s*(\w+)", Path(path + ".meta").read_text(encoding="utf-8"), re.M)
    except OSError:
        return ""
    return m.group(1) if m else ""


def assembly_map(tracked: list[str]) -> dict[str, tuple[str, str]]:
    """folder -> (assembly name, folder of its .asmdef), for folders with an .asmdef or .asmref."""
    folders, homes, by_guid, refs = {}, {}, {}, {}
    for f in tracked:
        p = PurePosixPath(f)
        if p.suffix == ".asmdef":
            name = read_json(f).get("name") or p.stem
            folders[str(p.parent)] = (name, str(p.parent))
            homes[name] = str(p.parent)
            by_guid[guid_of(f)] = name
        elif p.suffix == ".asmref":
            refs[str(p.parent)] = read_json(f).get("reference", "")
    for folder, ref in refs.items():
        name = by_guid.get(ref[5:], ref) if ref.startswith("GUID:") else ref
        folders[folder] = (name, homes.get(name, folder))
    return folders


def assembly_of(f: str, folders: dict[str, tuple[str, str]]) -> tuple[str, str] | None:
    p = PurePosixPath(f)
    for parent in p.parents:
        if str(parent) in folders:
            return folders[str(parent)]
    parts = p.parts
    if "Assets" not in parts:
        return None
    i = parts.index("Assets")
    root = "/".join(parts[:i]) or "."
    inner = parts[i + 1:-1]
    editor = "-Editor" if "Editor" in inner else ""
    firstpass = "-firstpass" if inner and inner[0] in FIRSTPASS else ""
    return f"Assembly-CSharp{editor}{firstpass}", root


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("limit", type=int)
    p.add_argument("--all", action="store_true")
    args, _ = p.parse_known_args()
    tracked = git_files("ls-files")
    folders = assembly_map(tracked)
    totals: dict[tuple[str, str], int] = defaultdict(int)
    for f in tracked:
        if f.endswith(".cs") and Path(f).is_file():
            key = assembly_of(f, folders)
            if key:
                totals[key] += count_lines(Path(f))
    if args.all:
        wanted = set(totals)
    else:
        staged = git_files("diff", "--cached", "--name-only", "--diff-filter=ACMR")
        wanted = {assembly_of(f, folders) for f in staged if f.endswith(".cs")} - {None}
    errors = [f"assembly {name} ({where}): {totals[(name, where)]} lines of C#, limit {args.limit}"
              for name, where in sorted(wanted) if totals[(name, where)] > args.limit]
    print("\n".join(errors + ["", GUIDANCE]) if errors else "")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
