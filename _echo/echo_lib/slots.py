"""The identity and the guard of a slot's reservation, shared by slots.py and the writers of a slot's files.

A slots.py slot is `<main>.slots/<n>`, a worktree next to the main checkout. `<git-common-dir>/echo-slots/<n>.json`
holds its reservation: an opaque `id`, the task, branch and base, the time. The folder is handed to another task
while its path stays, so a task binds to the holder's `id`, never to the path, the branch or the second it was made.
A holder from an older slots.py has no id; it is accepted only when its four fields are complete, and is identified
by them (the migration says to reserve the slot again for a fresh id).

One OS lock per slot (`<git-common-dir>/echo-slots/<n>.guard`) serializes reserve, borrow, release and every write a
task does in the slot. The lock and the identity check live in the writer (`write_guard`), so a writer that outlives
its launcher still holds the slot; a reader that only queues work (`guard`) uses an ancestor's lock through
ECHO_SLOT_GUARD and never writes under it. `locked(wait=...)` is the primitive: None waits, 0 tries once, a number
bounds the wait.
"""
import contextlib
import json
import os
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import gitinfo
from .errors import EchoError

DIR = "echo-slots"  # <git-common-dir>/echo-slots
GUARD_ENV = "ECHO_SLOT_GUARD"  # a slot path whose guard an ancestor holds
EXPECT_ENV = "ECHO_SLOT_EXPECT"  # the reservation a write must still find


class Unverifiable(Exception):
    """A reservation cannot be read or is not a complete record. Trust nothing."""


class Stale(Exception):
    """The slot no longer holds the reservation the writer was queued for."""


@dataclass(frozen=True)
class Slot:
    path: Path
    number: int
    main: Path
    common: Path

    @property
    def holder(self) -> Path:
        return self.common / DIR / f"{self.number}.json"

    @property
    def guard(self) -> Path:
        return self.common / DIR / f"{self.number}.guard"

    def read(self) -> dict | None:
        """The reservation's record; None when nobody holds the slot. A holder that is empty, damaged or incomplete
        is Unverifiable: slots.py writes it whole, so one that cannot be read is a reservation nobody can trust."""
        p = self.holder
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise Unverifiable(f"slot {self.number}'s reservation is unreadable ({e})") from None
        if not isinstance(data, dict):
            raise Unverifiable(f"slot {self.number}'s reservation is not an object")
        if "id" in data:  # a current record; every field complete, the id opaque
            fields = ("id", "task", "base", "time")
        else:  # an older slots.py wrote the four fields, no id
            fields = ("task", "base", "time")
        if any(not isinstance(data.get(k), str) or not data.get(k) for k in fields) \
                or not isinstance(data.get("branch"), str):
            raise Unverifiable(f"slot {self.number}'s reservation is incomplete: {sorted(data)}")
        return data

    def identity(self, data: dict | None) -> str | None:
        """What ties a task to one reservation: the opaque id, or the complete older record's own fields."""
        if data is None:
            return None
        if "id" in data:
            return data["id"]
        return json.dumps({k: data.get(k) for k in ("task", "branch", "base", "time")},
                          sort_keys=True, separators=(",", ":"))

    def claim(self, info: dict) -> bool:
        """Write a new holder, whole, if nobody holds the slot. The caller holds the guard; O_EXCL also keeps a
        process that predates the guard from overwriting a reservation."""
        self.holder.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.holder, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        try:
            os.write(fd, json.dumps(info).encode("utf-8"))
        finally:
            os.close(fd)
        return True

    @contextlib.contextmanager
    def locked(self, wait: float | None = None):
        """Hold the slot's guard: None waits until it is free, 0 tries once, a number waits that long. A busy slot
        after the wait is the caller's retryable condition, said as an EchoError."""
        self.guard.parent.mkdir(parents=True, exist_ok=True)
        began = time.monotonic()
        with open(self.guard, "a+b") as f:
            while True:
                try:
                    _lock(f, True)
                    break
                except OSError:
                    if wait is not None and time.monotonic() - began >= wait:
                        raise EchoError(f"slot {self.number} is busy: another reserve, release or compression holds it")
                    time.sleep(0.05)
            try:
                yield self
            finally:
                _lock(f, False)


def _lock(f, on: bool) -> None:
    """Lock the file's first byte without waiting (raises OSError when held), or unlock it."""
    if os.name == "nt":
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK if on else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(f, (fcntl.LOCK_EX | fcntl.LOCK_NB) if on else fcntl.LOCK_UN)


def _git(root: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8")
    except FileNotFoundError:
        raise Unverifiable("git not found") from None
    if r.returncode != 0:
        raise Unverifiable(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    return r.stdout


def slot_of(root: Path) -> Slot | None:
    """The slot `root` is, or None for an ordinary checkout; Unverifiable when git cannot say which it is."""
    root = Path(root).resolve()
    first = (_git(root, "worktree", "list", "--porcelain").splitlines() or [""])[0]
    if not first.startswith("worktree "):
        raise Unverifiable(f"git named no worktree for {root}")
    main = Path(first.split(" ", 1)[1])
    if not gitinfo.same_path(root.parent, main.parent / f"{main.name}.slots"):
        return None  # an ordinary checkout (or a directory inside one)
    if not root.name.isdigit():
        raise Unverifiable(f"{root} is in a slots folder but is not a slot")
    common = Path(_git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    return Slot(root, int(root.name), main, common)


def containing(root: Path) -> Slot | None:
    """The slot the checkout of `root` is: a project nested inside a slot belongs to that slot's reservation."""
    return slot_of(gitinfo.worktree(root))


def new_id() -> str:
    """A fresh, opaque reservation identity: two reserves of the same task and branch never share one."""
    return uuid.uuid4().hex


def held_by_ancestor(slot: Slot) -> bool:
    """Whether the caller runs under a process that already holds this slot's guard (ECHO_SLOT_GUARD)."""
    marker = os.environ.get(GUARD_ENV)
    return bool(marker) and gitinfo.same_path(Path(marker), slot.path)


def guard(slot: Slot, wait: float | None = None):
    """The slot's guard for a read or a queued task; an ancestor's marker means the holder cannot change here."""
    if held_by_ancestor(slot):
        return contextlib.nullcontext(slot)
    return slot.locked(wait)


@contextlib.contextmanager
def write_guard(root: Path, expected: str | None = None):
    """Hold the guard of the slot the checkout of `root` is in while a writer mutates it, and refuse when the slot no
    longer holds `expected` (the reservation the write was queued for). The guared is the writer's own: a writer that
    outlives the process that started it still holds the slot. Yields the Slot (None for an ordinary checkout)."""
    slot = containing(root)
    if slot is None:
        yield None
        return
    if held_by_ancestor(slot):  # a nested write under a guarded writer: no second lock, the holder is stable
        data = slot.read()
        if expected is not None and slot.identity(data) != expected:
            raise Stale(f"slot {slot.number} no longer holds the reservation this write was queued for")
        yield slot
        return
    with slot.locked():
        data = slot.read()
        if expected is not None and slot.identity(data) != expected:
            raise Stale(f"slot {slot.number} no longer holds the reservation this write was queued for")
        previous = os.environ.get(GUARD_ENV)
        os.environ[GUARD_ENV] = str(slot.path)
        try:
            yield slot
        finally:
            if previous is None:
                os.environ.pop(GUARD_ENV, None)
            else:
                os.environ[GUARD_ENV] = previous
