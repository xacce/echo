"""The builder: a unit's sources -> an immutable artifact keyed by its recipe hash (spec/build.md)."""
import ast
import hashlib
import json
import os
import shutil
import stat
import tempfile
import time
from pathlib import Path

from . import units
from .errors import EchoError

BUILDER = 1  # grows when the artifact layout or the recipe changes: every hash changes with it
TEXT = {".py", ".md", ".json", ".txt", ".toml", ".yml", ".yaml", ".cfg", ".ini", ".html", ".css", ".js", ".sh",
        ".ps1"}
WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
MAX_PATH = 200
RENAME_TRIES = 21  # Windows: a scanner or indexer holding a just written file refuses the rename for a moment


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def content(path: Path) -> bytes:
    """A file's shipped bytes: text without BOM and with LF line ends; anything else as it is."""
    data = path.read_bytes()
    if path.suffix.lower() in TEXT:
        if data.startswith(b"\xef\xbb\xbf"):
            data = data[3:]
        data = data.replace(b"\r\n", b"\n")
    return data


def _walk(top: Path, rel: str):
    for p in sorted(top.iterdir()):
        if p.name in units.IGNORED or p.suffix == ".pyc":
            continue
        if p.is_symlink() or (os.name == "nt" and p.is_dir() and _is_junction(p)):
            raise EchoError(f"{p}: links are not built")
        r = f"{rel}/{p.name}"
        if p.is_dir():
            yield from _walk(p, r)
        else:
            yield r, p


def _is_junction(p: Path) -> bool:
    try:
        return bool(os.lstat(p).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except (AttributeError, OSError):
        return False


def shipped(unit: units.Unit, dirs: set[str]) -> list[tuple[str, Path]]:
    """(artifact path, source file) of everything the unit ships, sorted; `dirs`: the data-point dirs it may have."""
    out = [("unit.json", unit.path / "unit.json")]
    pkg = "py/" + unit.package.replace(".", "/")
    for entry in sorted(unit.path.iterdir()):
        name = entry.name
        if name in units.IGNORED or name == "unit.json" or name in ("changes", "tests"):
            continue
        if name == "src" and entry.is_dir():
            out += [(pkg + r, p) for r, p in _walk(entry, "")]
        elif name == "migrate" and entry.is_dir():
            out += list(_walk(entry, "migrate"))
        elif name in dirs and entry.is_dir():
            out += list(_walk(entry, name))
        elif entry.is_dir() and not any(_walk(entry, name)):
            continue  # holds only what is never built (__pycache__, *.pyc): a leftover of removed sources
        else:
            raise EchoError(f"{entry}: not part of a unit (src/, migrate/, changes/, tests/, unit.json, or the dir "
                            f"of a data point: {', '.join(sorted(dirs)) or 'none here'})")
    seen: dict[str, str] = {}
    for rel, _ in out:
        low = rel.lower()
        if low in seen:
            raise EchoError(f"{unit.name}: {rel} and {seen[low]} differ only in case")
        seen[low] = rel
        if len(rel) > MAX_PATH:
            raise EchoError(f"{unit.name}: {rel}: path longer than {MAX_PATH}")
        for part in rel.split("/"):
            if part.split(".")[0].lower() in WINDOWS_RESERVED:
                raise EchoError(f"{unit.name}: {rel}: {part!r} is a reserved name on Windows")
    return sorted(out)


def recipe(unit: units.Unit, dirs: set[str]) -> tuple[str, list[tuple[str, Path, bytes]]]:
    files = [(rel, src, content(src)) for rel, src in shipped(unit, dirs)]
    doc = {"builder": BUILDER, "files": [[rel, sha(data)] for rel, _, data in files]}
    return sha(canonical(doc)), files


CONTRACT = ("exports", "points", "commands", "settings", "data")


def contract(unit: units.Unit) -> str:
    """What dependents and projects see of a unit, as a hash: its exports, points, commands, settings, stores. When it
    changes, the unit's `api` must grow (checked against the last release)."""
    return sha(canonical({k: unit.data.get(k) for k in CONTRACT}))


# imports ----------------------------------------------------------------------------------------------------------

def _imports(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield node.lineno, a.name, []
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.lineno, node.module, [a.name for a in node.names]


def check_imports(unit: units.Unit, deps: dict[str, units.Unit]) -> None:
    """Core: only `echo.api`; another unit: only its exported modules, only when required (spec/build.md)."""
    if unit.name == "core":
        return
    own = unit.package
    allowed = {units.package(n): (n, deps[n].exported_modules) for n in unit.requires if n in deps}
    src = unit.path / "src"
    if not src.is_dir():
        return
    problems = []
    for rel, path in _walk(src, ""):
        if not rel.endswith(".py"):
            continue
        try:
            tree = ast.parse(path.read_bytes(), str(path))
        except SyntaxError as e:
            raise EchoError(f"{path}:{e.lineno}: {e.msg}")
        for line, module, names in _imports(tree):
            where = f"{path}:{line}"
            if module == "echo" or module.startswith("echo."):
                if module == "echo" and set(names) <= {"api"} or module == "echo.api":
                    continue
                problems.append(f"{where}: {module}: a unit imports only echo.api from core")
            elif module == "echo_ext" or module.startswith("echo_ext."):
                if module == own or module.startswith(own + "."):
                    continue
                target = next((p for p in allowed if module == p or module.startswith(p + ".")), None)
                if target is None:
                    problems.append(f"{where}: {module}: not a unit this one requires")
                    continue
                name, exported = allowed[target]
                rest = module[len(target) + 1:]
                wanted = [rest] if rest else names
                bad = [m for m in wanted if not any(m == e or m.startswith(e + ".") for e in exported)]
                if bad:
                    problems.append(f"{where}: {', '.join(bad)}: not exported by {name}")
    if problems:
        raise EchoError(f"{unit.name}: imports break the contract:\n  " + "\n  ".join(problems))


def _handler_ok(unit: units.Unit, handler: str) -> str | None:
    module, _, func = handler.partition(":")
    base = unit.path / "src" / Path(*module.split("."))
    path = base.with_suffix(".py") if base.with_suffix(".py").is_file() else base / "__init__.py"
    if not path.is_file():
        return f"{handler}: no module {module} in src/"
    tree = ast.parse(path.read_bytes(), str(path))
    names = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    names |= {t.id for n in tree.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
    return None if func in names else f"{handler}: no function {func} in {path.name}"


def check_handlers(unit: units.Unit) -> None:
    handlers = list(unit.commands.values())
    handlers += [c["run"] for items in unit.contrib.values() for c in items if "run" in c]
    handlers += [o["run"] for o in unit.data.get("override", {}).values() if "run" in o]
    problems = [p for h in handlers if (p := _handler_ok(unit, h))]
    if problems:
        raise EchoError(f"{unit.name}: handlers not found:\n  " + "\n  ".join(problems))


# artifacts --------------------------------------------------------------------------------------------------------

def artifact_dir(root: Path, unit: units.Unit, h: str) -> Path:
    """Where an artifact lies under a store layout root (ECHO_HOME/store or a clone's dev builds)."""
    return root / "core" / h if unit.name == "core" else root / "bundles" / unit.name / h


def _put(tmp: Path, dest: Path) -> None:
    """Rename a built temp dir into place. A refusal (Windows: something holds a file in it open) is waited out,
    RENAME_TRIES tries 50 ms apart; `dest` made meanwhile is another builder's, with the same contents."""
    for attempt in range(1, RENAME_TRIES + 1):
        try:
            os.replace(tmp, dest)
            return
        except OSError as e:
            if dest.is_dir():  # another builder won the race with the same contents
                return
            retryable = isinstance(e, PermissionError) or getattr(e, "winerror", None) in (5, 32)
            if not retryable or attempt == RENAME_TRIES:
                raise
        time.sleep(0.05)


def build(unit: units.Unit, deps: dict[str, units.Unit], dirs: set[str], root: Path) -> tuple[str, Path]:
    """Build `unit` into the store layout at `root`; returns (hash, artifact dir). An artifact already there is kept:
    the same hash is the same contents."""
    check_imports(unit, deps)
    check_handlers(unit)
    h, files = recipe(unit, dirs)
    dest = artifact_dir(root, unit, h)
    if dest.is_dir():
        return h, dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{h[:12]}-", dir=dest.parent))
    try:
        for rel, _, data in files:
            out = tmp / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
        _put(tmp, dest)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
    return h, dest


def verify(path: Path) -> str:
    """The hash an artifact directory's contents give (what `build` named it)."""
    files = []
    for rel, p in _walk(path, ""):
        files.append([rel[1:], sha(p.read_bytes())])
    return sha(canonical({"builder": BUILDER, "files": sorted(files)}))
