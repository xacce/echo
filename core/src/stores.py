"""Data stores (spec/data.md): where a unit's store lies, its format stamp, locks, atomic writes."""
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .errors import EchoError

STAMP = ".format"


def location(scope: str, unit: str, store: str, worktree: Path, common_dir: Path, home: Path) -> Path:
    base = {"git": worktree / "_echo" / "data", "clone": common_dir / "echo" / "data", "machine": home / "state"}
    return base[scope] / unit / store


def stamp(path: Path) -> int | None:
    try:
        return int(json.loads((path / STAMP).read_text(encoding="utf-8"))["format"])
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError) as e:
        raise EchoError(f"{path / STAMP}: not a format stamp ({e})")


def set_stamp(path: Path, fmt: int) -> None:
    write_atomic(path / STAMP, (json.dumps({"format": fmt}) + "\n").encode())


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Store:
    def __init__(self, unit: str, name: str, spec: dict, path: Path, lock_path: Path | None = None):
        """`lock_path`: where the lock file lies; a `git` store's is outside the worktree (git never sees it)."""
        self.unit, self.name, self.spec, self.path = unit, name, spec, path
        self.lock_path = lock_path or path / ".lock"
        self.id = f"{unit}:{name}"

    def open(self) -> "Store":
        """Create on first use with the unit's format; refuse a format this unit does not read."""
        want = self.spec["format"]
        have = stamp(self.path)
        if have is None:
            self.path.mkdir(parents=True, exist_ok=True)
            set_stamp(self.path, want)
        elif have < want:
            if self.spec.get("kind", "data") != "data":
                for p in self.path.iterdir():
                    if p.name != STAMP:
                        _remove(p)
                set_stamp(self.path, want)
            else:
                raise EchoError(f"store {self.id} is format {have}, this echo needs {want}: run `echo-install use`")
        elif have > want:
            raise EchoError(f"store {self.id} is format {have}, newer than this echo ({want})")
        return self

    @contextmanager
    def lock(self, shared: bool = False):
        """An OS file lock of the store, held until the block ends (or the process dies). Windows has no shared
        lock in the stdlib: there a shared lock is exclusive."""
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        f = open(self.lock_path, "a+b")
        try:
            _lock(f, shared)
            yield self
        finally:
            _unlock(f)
            f.close()

    def write(self, rel: str, data: bytes | str) -> Path:
        p = self._inside(rel)
        write_atomic(p, data.encode("utf-8") if isinstance(data, str) else data)
        return p

    def append(self, rel: str, line: str) -> None:
        """One line, appended in a single write (O_APPEND): concurrent appenders never interleave a line."""
        p = self._inside(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        data = (line.rstrip("\n") + "\n").encode("utf-8")
        fd = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)

    def _inside(self, rel: str) -> Path:
        p = (self.path / rel).resolve()
        if self.path.resolve() not in p.parents:
            raise EchoError(f"{rel}: outside store {self.id}")
        return p


def _remove(p: Path) -> None:
    import shutil
    if p.is_dir():
        shutil.rmtree(p)
    else:
        p.unlink()


if os.name == "nt":
    import msvcrt

    def _lock(f, shared):
        import time
        # LK_LOCK gives up after 10 tries; a store lock waits for its holder however long it holds
        while True:
            try:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                time.sleep(0.05)

    def _unlock(f):
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
else:
    import fcntl

    def _lock(f, shared):
        fcntl.flock(f.fileno(), fcntl.LOCK_SH if shared else fcntl.LOCK_EX)

    def _unlock(f):
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
