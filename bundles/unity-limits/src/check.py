"""A Unity assembly has at most max_lines lines of C#. An assembly is a folder with an .asmdef plus its subfolders,
except those with their own .asmdef / .asmref (an .asmref folder belongs to the referenced assembly). C# outside
any .asmdef goes to Assembly-CSharp, -Editor for files under an Editor folder, -firstpass under Plugins /
Standard Assets."""
import json
import re
from pathlib import PurePosixPath

from echo_ext.file_limits.lines import check_groups

FIRSTPASS = ("Plugins", "Standard Assets", "Pro Standard Assets")
GUIDANCE = """\
An assembly is an area of responsibility with its own dependencies, not a folder that got full. Find out why it
grew. Code that belongs to another area: move it to the assembly that owns it. A part with its own reason to
change and a narrower set of dependencies: that part is a new assembly; name its responsibility and the
direction of its references before you create its .asmdef. Moving files out by size, or a Common/Shared/Utils
assembly that everything references, passes this check and makes the architecture worse. If you cannot justify
a new boundary, stop and tell the user: the code has outgrown its layout, and that is a design decision."""


def _json(view, f: str) -> dict:
    try:
        return json.loads((view.read(f) or b"{}").decode("utf-8-sig"))
    except ValueError:
        return {}


def _guid(view, f: str) -> str:
    m = re.search(r"^guid:\s*(\w+)", (view.read(f + ".meta") or b"").decode("utf-8", "replace"), re.M)
    return m.group(1) if m else ""


def assembly_map(view) -> dict[str, tuple[str, str]]:
    """folder -> (assembly name, folder of its .asmdef), for folders with an .asmdef or .asmref."""
    folders, homes, by_guid, refs = {}, {}, {}, {}
    for f in view.files:
        p = PurePosixPath(f)
        if p.suffix == ".asmdef":
            name = _json(view, f).get("name") or p.stem
            folders[str(p.parent)] = (name, str(p.parent))
            homes[name] = str(p.parent)
            by_guid[_guid(view, f)] = name
        elif p.suffix == ".asmref":
            refs[str(p.parent)] = _json(view, f).get("reference", "")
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


def _check(api, staged: bool) -> None:
    folders = None

    def group_of(view, f):
        nonlocal folders
        if folders is None:
            folders = assembly_map(view)
        return assembly_of(f, folders)

    check_groups(api, staged, group_of, ".cs", lambda k, n: f"assembly {k[0]} ({k[1]}): {n} lines of C#",
                 api.settings["max_lines"], GUIDANCE)


def staged(api, payload):
    _check(api, True)


def everything(api, payload):
    _check(api, False)
