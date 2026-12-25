"""One run's report: `report.md` for a person, `report.json` with the same content."""
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

from echo.api import EchoError

RUNS = ".gates-runs"
LOCK = "echo-gates.lock"
MANIFEST = "reports.json"
MD, JSON = "report.md", "report.json"


def place(entry: dict) -> str:
    """An entry as `gates run` takes it: `path` or `path:FROM-TO,FROM-TO`."""
    lines = ",".join(f"{first}-{last}" for first, last in entry["ranges"] or ())
    return entry["path"] + (f":{lines}" if lines else "")


def headline(doc: dict) -> str:
    return (f"{doc['result']} (violations: {len(doc['violations'])}, not checked: {len(doc['unchecked'])}, "
            f"files: {len(doc['entries'])}, gates: {len(doc['validators'])})")


def _item(text: str) -> str:
    return "- " + text.strip().replace("\n", "\n  ")


def _section(title: str, items: list[str]) -> list[str]:
    return ["", f"## {title}", "", *(items or ["None."])]


def markdown(doc: dict) -> str:
    out = [f"# Gates: {headline(doc)}", "", f"Exit code {doc['exit']}."]
    if doc["only"] is not None:
        out[-1] += f" Only: {', '.join(doc['only'])}."
    out += _section("Violations", [
        _item(f"**{v['grade']}** `{v['path']}{'' if v['line'] is None else ':' + str(v['line'])}` {v['kind']} "
              f"({v['validator']}): {v['why']}") for v in doc["violations"]])
    out += _section("Not checked", [
        _item(f"{u['by']}{' ' + u['validator'] if u['validator'] else ''}"
              f"{' `' + u['path'] + '`' if u['path'] else ''}: {u['why']}") for u in doc["unchecked"]])
    out += _section("Gates", [_item(name) for name in doc["validators"]])
    out += _section("Files", [_item(f"`{place(e)}`") for e in doc["entries"]])
    return "\n".join(out) + "\n"


def _owned(folder: Path) -> set[str]:
    """Only unmodified files from the last publication belong to gates."""
    manifest = folder / RUNS / MANIFEST
    if not manifest.is_file():
        return set()
    try:
        hashes = json.loads(manifest.read_bytes())
    except (ValueError, OSError):
        return set()
    if not isinstance(hashes, dict):
        return set()
    return {name for name in (MD, JSON) if (path := folder / name).is_file() and not path.is_symlink()
            and hashes.get(name) == hashlib.sha256(path.read_bytes()).hexdigest()}


def inputs(root: Path, names: set[str]) -> set[str]:
    """Exclude logs and reports from previous runs, even when this run writes elsewhere."""
    folders = set()
    for name in names:
        parent, _, leaf = name.rpartition("/")
        if leaf in (MD, JSON):
            folders.add(parent)
        if f"/{RUNS}/" in "/" + name:
            folders.add(("/" + name).partition(f"/{RUNS}/")[0].lstrip("/"))
    for parent in folders:
        folder = root / parent
        if not (folder / RUNS / LOCK).is_file():
            continue
        prefix = parent + "/" if parent else ""
        names = {n for n in names if not n.startswith(prefix + RUNS + "/")}
        names.difference_update(prefix + name for name in _owned(folder))
    return names


@contextmanager
def output(folder: Path):
    """Lock the destination itself, including when two different clones share it in CI."""
    logs = folder / RUNS
    if logs.is_symlink() or (logs / LOCK).is_symlink() or (logs.exists() and not (logs / LOCK).is_file()):
        raise EchoError(f"refusing to use an unrelated folder: {logs}")
    if not logs.exists() and any(os.path.lexists(folder / name) for name in (MD, JSON)):
        raise EchoError(f"refusing to replace existing reports in {folder}: choose another --out folder")
    logs.mkdir(parents=True, exist_ok=True)
    with (logs / LOCK).open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            raise EchoError(f"cannot lock the gates output folder {folder}: {e}") from None
        # Check both names before removing either. Closing the handle releases the OS lock.
        owned = _owned(folder)
        for name in (MD, JSON):
            if os.path.lexists(folder / name) and name not in owned:
                raise EchoError(f"refusing to replace {folder / name}: choose another --out folder")
        for name in owned:
            (folder / name).unlink()
        if owned:
            (logs / MANIFEST).unlink()
        yield


def logs(folder: Path) -> Path:
    return Path(tempfile.mkdtemp(prefix="run-", dir=folder / RUNS))


def _publish(source: Path, target: Path):
    """Expose the complete file without replacing a name created during the run."""
    if os.name == "nt":
        source.rename(target)
    else:
        os.link(source, target)  # POSIX rename would overwrite an existing file.


def write(folder: Path, doc: dict) -> tuple[Path, Path]:
    """Publish hashes before either report becomes visible to a concurrent worktree snapshot."""
    texts = {MD: markdown(doc), JSON: json.dumps(doc, ensure_ascii=False, indent=1) + "\n"}
    with tempfile.TemporaryDirectory(dir=folder / RUNS) as tmp:
        stage = Path(tmp)
        hashes = {}
        for name, text in texts.items():
            data = text.encode("utf-8", "backslashreplace")
            (stage / name).write_bytes(data)
            hashes[name] = hashlib.sha256(data).hexdigest()
        (stage / MANIFEST).write_bytes(json.dumps(hashes).encode())
        (stage / MANIFEST).replace(folder / RUNS / MANIFEST)
        for name in texts:
            _publish(stage / name, folder / name)
    return folder / MD, folder / JSON
