"""Source trees: the units a tree holds, built into the clone's dev builds, and the dev set `--from` runs on."""
import io
import json
import subprocess
import tarfile
from pathlib import Path

from . import build, schema, sets, units
from .errors import EchoError
from .host import build_roots, common_dir, home

PIN = Path("_echo") / "client" / "echo.pin"


def discover(tree: Path) -> dict[str, units.Unit]:
    """Units of a source tree: `core/`, `bundles/<b>/`, or a unit at the tree's root (a third-party bundle)."""
    dirs = []
    if (tree / "unit.json").is_file():
        dirs.append(tree)
    if (tree / "core" / "unit.json").is_file():
        dirs.append(tree / "core")
    if (tree / "bundles").is_dir():
        dirs += [d for d in sorted((tree / "bundles").iterdir()) if (d / "unit.json").is_file()]
    found: dict[str, units.Unit] = {}
    for d in dirs:
        u = units.read(d)
        if u.name in found:
            raise EchoError(f"unit {u.name} twice in {tree}: {found[u.name].path}, {d}")
        found[u.name] = u
    packages: dict[str, str] = {}
    for u in found.values():
        if u.package in packages:
            raise EchoError(f"units {packages[u.package]} and {u.name} map to the same package {u.package}")
        packages[u.package] = u.name
    return found


def archive(repo: Path, rev: str, dest: Path) -> Path:
    """The tree of commit `rev` of the git repository `repo`, as committed (nothing of a worktree), into `dest`."""
    r = subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", rev], capture_output=True)
    if r.returncode != 0:
        raise EchoError(f"git archive {rev}: {r.stderr.decode(errors='replace').strip()}")
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tf:
        tf.extractall(dest, filter="data")
    return dest


def read_pin(root: Path) -> dict | None:
    p = root / PIN
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as e:
        raise EchoError(f"{p}: {e}")
    errs = schema.errors(doc, schema.load_spec("pin"))
    if errs:
        raise EchoError(f"{p}: not a pin:\n  " + "\n  ".join(errs))
    return doc



def installed(name: str, entry: dict, roots: list[Path]) -> units.Unit:
    stub = units.Unit(Path(), {"name": name})
    for r in roots:
        d = build.artifact_dir(r, stub, entry["hash"])
        if (d / "unit.json").is_file():
            u = units.read(d)
            u.hash, u.origin = entry["hash"], entry["from"]
            return u
    raise EchoError(f"{name} {entry['hash'][:12]} is not installed: run echo-install attach")


def build_units(found: dict[str, units.Unit], available: dict[str, units.Unit], out: Path, origin: str) -> None:
    """Build every unit of `found` into the store layout `out`; sets their hash and origin."""
    for u in found.values():
        h, _ = build.build(u, available, sets.dirs_for(u, available), out)
        u.hash, u.origin = h, origin


def dev_set(root: Path, tree: Path, echo_home: Path | None = None) -> tuple[Path, Path]:
    """The project's set with the tree's units built in place of the pinned ones (spec/build.md, --from).
    Returns (the set document, the core artifact's py dir)."""
    tree = tree.resolve()
    common = common_dir(root)
    out = common / "echo" / "build"
    found = discover(tree)
    if not found:
        raise EchoError(f"{tree}: no units (core/, bundles/<b>/ or unit.json)")
    pin = read_pin(root)
    roots = build_roots(common, echo_home or home())
    available: dict[str, units.Unit] = {}
    if pin:
        for name, entry in {"core": pin["core"], **pin["units"]}.items():
            if name not in found:
                available[name] = installed(name, entry, roots)
    available.update(found)
    build_units(found, available, out, f"tree:{tree}")
    wanted = list(pin["units"]) if pin else [n for n in found if n != "core"]
    local = root / "_echo" / "local" / "unit.json"
    if local.is_file():
        wanted += list(units.read(local.parent).requires)
    members = [available[n] for n in sets.closure(available, wanted)]
    sets.check(members)
    path = sets.write(sets.document(members), out)
    core = available["core"]
    return path, (build.artifact_dir(out, core, core.hash) if "core" in found else core.path) / "py"
