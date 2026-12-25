"""Data stores (spec/data.md): where a unit's store lies, its format stamp, locks, atomic writes."""
import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .errors import Busy, EchoError

STAMP = ".format"
KEY_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def location(scope: str, unit: str, store: str, worktree: Path, common_dir: Path, home: Path) -> Path:
    base = {"git": worktree / "_echo" / "data", "clone": common_dir / "echo" / "data", "machine": home / "state"}
    return base[scope] / unit / store


REPLACE_TRIES = 10  # Windows: a reader and a replace of one file refuse each other for a moment


def stamp(path: Path) -> int | None:
    """The store's format; None: no store yet. Windows refuses to open a stamp another process is putting in place
    (two first uses of a store at once): tried again, REPLACE_TRIES times 50 ms."""
    for attempt in range(REPLACE_TRIES):
        try:
            return int(json.loads((path / STAMP).read_text(encoding="utf-8"))["format"])
        except FileNotFoundError:
            return None
        except PermissionError:
            if attempt == REPLACE_TRIES - 1:
                raise
            time.sleep(0.05)
        except (ValueError, KeyError, TypeError) as e:
            raise EchoError(f"{path / STAMP}: not a format stamp ({e})")


def set_stamp(path: Path, fmt: int) -> None:
    write_atomic(path / STAMP, (json.dumps({"format": fmt}) + "\n").encode())


def write_atomic(path: Path, data: bytes) -> None:
    """Temp file + replace: a reader never sees the file torn. A reader holding it open (Windows refuses the replace
    then) is waited for, REPLACE_TRIES times 50 ms."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        for attempt in range(REPLACE_TRIES):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == REPLACE_TRIES - 1:
                    raise
                time.sleep(0.05)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Store:
    def __init__(self, unit: str, name: str, spec: dict, path: Path, lock_path: Path | None = None):
        """`lock_path`: where the lock file lies; a `git` store's is outside the worktree (git never sees it). The
        keyed locks lie next to it: `<store>/.locks/` or, for a `git` store, `<store>.locks/` by its lock file."""
        self.unit, self.name, self.spec, self.path = unit, name, spec, path
        self.lock_path = lock_path or path / ".lock"
        self.locks_dir = lock_path.with_name(f"{name}.locks") if lock_path else path / ".locks"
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
    def lock(self, shared: bool = False, key: str | None = None, wait: float | None = None):
        """An OS file lock, held until the block ends (or the process dies): the whole store's, or with `key` one of
        its own (a record, a slot: `[A-Za-z0-9._-]+`), independent of the store's and of other keys. `wait`: None
        waits for the holder however long it holds, 0 tries once, a number waits that long; then `Busy`. Windows has
        no shared lock in the stdlib: there a shared lock is exclusive."""
        if key is None:
            path = self.lock_path
        elif KEY_RE.match(key):
            path = self.locks_dir / f"{key}.lock"
        else:
            raise EchoError(f"store {self.id}: bad lock key {key!r} (letters, digits, . _ -)")
        path.parent.mkdir(parents=True, exist_ok=True)
        f = open(path, "a+b")
        try:
            began = time.monotonic()
            while not _try_lock(f, shared):
                if wait is not None and time.monotonic() - began >= wait:
                    raise Busy(f"store {self.id}: {'lock ' + key if key else 'the store'} is held by another process")
                time.sleep(0.05)
            try:
                yield self
            finally:
                _unlock(f)
        finally:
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

    def _try_lock(f, shared) -> bool:
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(f):
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
else:
    import fcntl

    def _try_lock(f, shared) -> bool:
        try:
            fcntl.flock(f.fileno(), (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock(f):
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
