"""A slot's reservation and its guard: what slots and every unit that writes a slot's files share.

A slot is `<main>.slots/<n>`, a worktree of the clone next to the main checkout. The clone store `slots:slots` holds
`<n>.json`, its reservation: an opaque `id`, the task, branch and base, the time. The folder is handed to another
task while its path stays, so a task binds to the reservation's `id`, never to the path, the branch or the second.

One lock per slot (the store's lock keyed `slot-<n>`) serializes reserve, borrow, release and every write a task does
in the slot. A writer takes it with `write_guard` (so a writer that outlives its launcher still holds the slot); a
reader that only queues work takes `guard`, and uses an ancestor's lock through ECHO_SLOT_GUARD. A caller passes its
own api (it requires slots).
"""
import contextlib
import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from echo import api as echo_api

GUARD_ENV = "ECHO_SLOT_GUARD"  # a slot path whose guard an ancestor holds
EXPECT_ENV = "ECHO_SLOT_EXPECT"  # the reservation a write must still find
FIELDS = ("id", "task", "base", "time")


class Unverifiable(echo_api.EchoError):
    """A reservation cannot be read or is not a complete record. Trust nothing."""


class Stale(echo_api.EchoError):
    """The slot no longer holds the reservation the writer was queued for."""


def _same(a: Path, b: Path) -> bool:
    return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))


@dataclass(frozen=True)
class Slot:
    number: int
    path: Path
    main: Path
    store: object  # the store slots:slots

    @property
    def holder(self) -> Path:
        return self.store.path / f"{self.number}.json"

    def read(self) -> dict | None:
        """The reservation; None when nobody holds the slot. One that is empty, damaged or incomplete is
        Unverifiable: slots writes it whole, so one that cannot be read is a reservation nobody can trust."""
        try:
            text = self.holder.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as e:
            raise Unverifiable(f"slot {self.number}'s reservation is unreadable ({e})") from None
        try:
            data = json.loads(text)
        except ValueError as e:
            raise Unverifiable(f"slot {self.number}'s reservation is unreadable ({e})") from None
        if not isinstance(data, dict) or any(not isinstance(data.get(k), str) or not data.get(k) for k in FIELDS) \
                or not isinstance(data.get("branch"), str):
            raise Unverifiable(f"slot {self.number}'s reservation is incomplete: "
                               f"{sorted(data) if isinstance(data, dict) else type(data).__name__}")
        return data

    def claim(self, info: dict) -> bool:
        """Write a new reservation, whole, if nobody holds the slot (the caller holds the guard; O_EXCL also keeps
        out a writer that does not)."""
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

    def drop(self) -> None:
        self.holder.unlink(missing_ok=True)

    def locked(self, wait: float | None = None):
        """The slot's guard: None waits, 0 tries once, a number waits that long; a busy slot then is `api.Busy`."""
        return self.store.lock(key=f"slot-{self.number}", wait=wait)


def identity(data: dict | None) -> str | None:
    """What ties a task to one reservation: its opaque id."""
    return None if data is None else data["id"]


def new_id() -> str:
    return uuid.uuid4().hex


def store(api):
    return api.of("slots").store("slots")


def layout(api) -> tuple[Path, Path]:
    """(the main checkout, the folder of its slots)."""
    first = (api.git("worktree", "list", "--porcelain").splitlines() or [""])[0]
    if not first.startswith("worktree "):
        raise Unverifiable(f"git named no worktree for {api.project.root}")
    main = Path(first.split(" ", 1)[1])
    return main, main.parent / f"{main.name}.slots"


def slot(api, n: int) -> Slot:
    main, root = layout(api)
    return Slot(n, root / str(n), main, store(api))


def containing(api, path: Path | None = None) -> Slot | None:
    """The slot the worktree of `path` (default: the one the command runs in) is, or None for any other checkout."""
    top = Path(api.git("rev-parse", "--show-toplevel", cwd=Path(path) if path else None))
    main, root = layout(api)
    if not _same(top.parent, root):
        return None
    if not top.name.isdigit():
        raise Unverifiable(f"{top} is in the slots folder but is not a slot")
    return Slot(int(top.name), top, main, store(api))


def held_by_ancestor(s: Slot) -> bool:
    marker = os.environ.get(GUARD_ENV)
    return bool(marker) and _same(Path(marker), s.path)


def guard(s: Slot, wait: float | None = None):
    """The slot's guard for a read or a queued task; under an ancestor that holds it, nothing to take."""
    return contextlib.nullcontext(s) if held_by_ancestor(s) else s.locked(wait)


@contextlib.contextmanager
def write_guard(api, path: Path | None = None, expected: str | None = None):
    """Hold the guard of the slot `path` is in while a writer changes it, and refuse (Stale) when the slot no longer
    holds `expected` (the reservation the write was queued for: a slots point's payload `reservation`, a child's
    ECHO_SLOT_EXPECT). Yields the Slot, None for a checkout that is no slot."""
    s = containing(api, path)
    if s is None:
        yield None
        return
    if held_by_ancestor(s):  # nested under a guarded writer: no second lock, the holder is stable
        _expect(s, expected)
        yield s
        return
    with s.locked():
        _expect(s, expected)
        previous = os.environ.get(GUARD_ENV)
        os.environ[GUARD_ENV] = str(s.path)
        try:
            yield s
        finally:
            if previous is None:
                os.environ.pop(GUARD_ENV, None)
            else:
                os.environ[GUARD_ENV] = previous


def _expect(s: Slot, expected: str | None) -> None:
    if expected is not None and identity(s.read()) != expected:
        raise Stale(f"slot {s.number} no longer holds the reservation this write was queued for")
