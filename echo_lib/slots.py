"""The identity and the guard of a slot's reservation, shared by slots.py and the scripts that read or write a slot's
files.

A slots.py slot is `<main>.slots/<n>`, a worktree next to the main checkout. `<git-common-dir>/echo-slots/<n>.json`
holds its reservation: an opaque `id`, the task, branch and base, the time. The holder is written on reserve or
borrow and deleted on release; the folder is then handed to the next task while its path stays, so a task binds to
the holder's `id`, never to the path, the branch or the second a reservation was made.

One OS lock per slot (`<git-common-dir>/echo-slots/<n>.guard`) serializes reserve, borrow, release and every read or
write a task does in the slot: a release waits for a write, a write sees the reservation it was queued for or
refuses. The lock is the OS's, so a killed process leaves nothing behind. ECHO_SLOT_GUARD names a slot whose guard an
ancestor already holds (a compress finish running its `set`): the holder cannot change under it, so the child uses
it without taking the same lock again.
"""
import contextlib
import json
import os
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .errors import EchoError

DIR = "echo-slots"  # <git-common-dir>/echo-slots
GUARD_ENV = "ECHO_SLOT_GUARD"  # a slot path whose guard the caller's ancestor holds
WAIT_ENV = "ECHO_SLOT_GUARD_WAIT"  # seconds to wait for a busy slot; tests set it small
WAIT_SECONDS = 120.0


class Unverifiable(Exception):
    """A reservation cannot be read: git did not answer, or the holder is empty or damaged. Trust nothing."""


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
        """The reservation's record; None when nobody holds the slot. An empty or damaged holder is Unverifiable:
        slots.py writes it whole, so one that cannot be read is a reservation nobody can trust."""
        p = self.holder
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise Unverifiable(f"slot {self.number}'s reservation is unreadable ({e})") from None
        if not isinstance(data, dict):
            raise Unverifiable(f"slot {self.number}'s reservation is not an object")
        return data

    def identity(self, data: dict | None) -> str | None:
        """What ties a task to one reservation. The holder's opaque id; a holder from before it (no id) falls back to
        its task, branch, base and time, and the migration says to reserve the slot again to give it a fresh id."""
        if data is None:
            return None
        rid = data.get("id")
        if isinstance(rid, str) and rid:
            return rid
        return json.dumps({k: data.get(k) for k in ("task", "branch", "base", "time")},
                          sort_keys=True, separators=(",", ":"))

    @contextlib.contextmanager
    def locked(self, wait: float | None = None):
        """Hold the slot's interprocess guard; a second holder waits `wait` seconds, then says the slot is busy."""
        if wait is None:
            wait = float(os.environ.get(WAIT_ENV) or WAIT_SECONDS)
        self.guard.parent.mkdir(parents=True, exist_ok=True)
        end = time.monotonic() + wait
        with open(self.guard, "a+b") as f:
            while True:
                try:
                    _lock(f, True)
                    break
                except OSError:
                    if time.monotonic() > end:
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


def _same(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))


def slot_of(root: Path) -> Slot | None:
    """The slot `root` is, or None for an ordinary checkout; Unverifiable when git cannot say which it is."""
    root = Path(root).resolve()
    first = (_git(root, "worktree", "list", "--porcelain").splitlines() or [""])[0]
    if not first.startswith("worktree "):
        raise Unverifiable(f"git named no worktree for {root}")
    main = Path(first.split(" ", 1)[1])
    if not _same(root.parent, main.parent / f"{main.name}.slots"):
        return None  # an ordinary checkout (or a directory inside one)
    if not root.name.isdigit():
        raise Unverifiable(f"{root} is in a slots folder but is not a slot")
    common = Path(_git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    return Slot(root, int(root.name), main, common)


def new_id() -> str:
    """A fresh, opaque reservation identity: two reserves of the same task and branch never share one."""
    return uuid.uuid4().hex


def held_by_ancestor(slot: Slot) -> bool:
    """Whether the caller runs under a process that already holds this slot's guard (ECHO_SLOT_GUARD)."""
    marker = os.environ.get(GUARD_ENV)
    return bool(marker) and _same(Path(marker), slot.path)


@contextlib.contextmanager
def guard(slot: Slot, wait: float | None = None):
    """The slot's guard, unless an ancestor already holds it (then the holder cannot change under this process)."""
    if held_by_ancestor(slot):
        yield slot
        return
    with slot.locked(wait):
        yield slot
