"""Slots: prepared worktrees of the clone that tasks reserve, one task at a time.

A slot is `<repo>/../<repo-name>.slots/<n>`, a worktree of the clone. A free slot stays at whatever commit its
last holder left it (any echo, or none). `reserve` moves it first and syncs after: it switches the slot to the
task's branch, then the `_echo/client` of that checkout writes its agent files (`sync`), so the agent in a slot
runs on the set its branch pins. A branch without `_echo/client` is refused as such, never reported as a lack of
slots. `borrow` (a run at a commit, no agent: ARC runs on its own build) only switches. Their count and tags are
settings of slots. Who holds a slot is the clone store `slots`: `<n>.json`, with a fresh opaque `id` per
reserve or borrow (state.py); the slot's guard serializes reserve, borrow and release against the writers of the
slot; a busy guard is an error, never a wait forever.

Tags: a slot carries any number; a tag names who may take it. Work is the tasks' tag: every slot carries it unless
the setting `tags` names its slots. {"ARC": "all", "Work": [1, 2, 3]}: every slot is ARC's, slots 1-3 also the
tasks'. `reserve` takes a free slot of its tag: --tag, else ECHO_SLOT_TAG, else Work. A slot shared by tags goes
to whoever reserves it first.

`pr start` reserves a slot (slots provides pr:start); a PR opened from a slot frees it (pr:after), unless
ECHO_PR_KEEP_SLOT=1 (a caller that will send the same session back to the slot keeps it).

The project's own steps for a slot are contributions to the veto points of slots (payload: slot, path, main; task,
branch and reservation on reserve and release; they run where the slots command runs, the slot is `path`):
  slots:created   once per slot, when its worktree is made (local configs, dependencies, caches). A refusal leaves
                  the slot unprepared: no task gets it, and the next `reserve`, `init` or `prepare` asks again.
                  Slots are never deleted.
  slots:reserved  on every reserve, after the task branch is made. A refusal frees the slot again.
  slots:released  on every release (by hand or after a PR). A refusal is a warning; the slot is freed.
A handler that starts a process writing the slot passes it the reservation (ECHO_SLOT_EXPECT is set for it).
"""
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from echo import api as echo_api
from echo_ext.pr import branches
from echo_ext.pr import pr as prmod

from . import state

CMD = "python _echo/client/echo.py slots"
WORK_TAG = "Work"  # the tasks' tag: every slot carries it unless the setting tags names its slots
TAG_ENV = "ECHO_SLOT_TAG"  # the tag `reserve` takes without --tag
KEEP_ENV = "ECHO_PR_KEEP_SLOT"  # 1: a PR opened from a slot keeps it
TASK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
TAG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")


class SlotError(echo_api.EchoError):
    pass


class Unprepared(SlotError):
    """The slot cannot be given to a task now; `reserve` tries the next one."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _json_get(doc, key: list[str]):
    for k in key:
        if not isinstance(doc, dict) or k not in doc:
            return None
        doc = doc[k]
    return doc


def _current_fragment(body: str, key: str) -> str | None:
    """The fragment as core's sync hashes it (spec/points.md): a JSON key value or a marker block."""
    if key.startswith("["):
        try:
            doc = json.loads(body) if body.strip() else {}
            ks = json.loads(key)
        except ValueError:
            return None
        if not isinstance(ks, list):
            return None
        v = _json_get(doc, ks)
        return None if v is None else json.dumps(v, sort_keys=True)
    start = body.find(f"<!-- echo:{key} -->")
    if start < 0:
        return None
    end_mark = f"<!-- /echo:{key} -->"
    end = body.find(end_mark, start)
    if end < 0:
        return None
    end += len(end_mark)
    if body[end:end + 1] == "\n":
        end += 1
    return body[start:end]


class Slots:
    """The clone's slots. `api`: the caller's (any unit that requires slots)."""

    def __init__(self, api):
        self.api = api.of("slots")
        self.main, self.root = state.layout(self.api)
        self.store = state.store(self.api)
        settings = self.api.settings
        self.count = settings["count"]
        self.tag_slots = self._tag_slots(settings["tags"])

    def _tag_slots(self, raw: dict) -> dict[str, list[int]]:
        """Tag -> the slots carrying it; Work: all when not named."""
        out = {WORK_TAG: list(range(1, self.count + 1))}
        for tag, v in raw.items():
            if v == "all":
                out[tag] = list(range(1, self.count + 1))
                continue
            wrong = sorted({n for n in v if not 1 <= n <= self.count})
            if not v or wrong:
                raise SlotError(f"slots setting tags: {tag} names slots {wrong or 'none'}, there are {self.count}")
            out[tag] = sorted(set(v))
        return out

    def tags(self) -> dict[int, list[str]]:
        out: dict[int, list[str]] = {n: [] for n in range(1, self.count + 1)}
        for tag, numbers in sorted(self.tag_slots.items()):
            for n in numbers:
                out[n].append(tag)
        return out

    def git(self, *args: str, cwd: Path | None = None, check: bool = True) -> str:
        return self.api.git(*args, cwd=cwd or self.main, check=check)

    def path(self, n: int) -> Path:
        return self.root / str(n)

    def slot(self, n: int) -> state.Slot:
        return state.Slot(n, self.path(n), self.main, self.store)

    def ready(self, n: int) -> Path:
        return self.store.path / f"{n}.ready"

    def preparing(self, n: int) -> Path:
        return self.store.path / f"{n}.preparing"

    def holder(self, n: int) -> dict | None:
        return self.slot(n).read()

    def worktrees(self) -> set[str]:
        lines = self.git("worktree", "list", "--porcelain").splitlines()
        return {os.path.normcase(str(Path(x.split(" ", 1)[1]).resolve())) for x in lines if x.startswith("worktree ")}

    def made(self, n: int) -> bool:
        return os.path.normcase(str(self.path(n).resolve())) in self.worktrees()

    def dirty(self, n: int) -> bool:
        return bool(self.git("status", "--porcelain", cwd=self.path(n)))

    def make(self, n: int, base: str) -> Path:
        """The slot's worktree, made at `base` (detached) if it is not; an existing one is left where it stands."""
        p = self.path(n)
        if not self.made(n):
            if p.exists():
                raise SlotError(f"{p} exists but is not a worktree of this repo")
            self.ready(n).unlink(missing_ok=True)
            self.root.mkdir(parents=True, exist_ok=True)
            self.git("worktree", "add", "-q", "--detach", str(p), base)
        return p

    def sync(self, n: int, at: str) -> None:
        """The slot's agent files, by the client of the checkout it was just moved to (`at`: its branch or commit).
        A failure is the checkout's, the same in every slot: a SlotError, never Unprepared (no other slot helps)."""
        client = self.path(n) / "_echo" / "client" / "echo.py"
        if not client.is_file():
            raise SlotError(f"{at} has no _echo/client/echo.py: echo cannot run in a slot at it")
        self.reconcile(n)
        r = subprocess.run([sys.executable, str(client), "sync"], cwd=self.path(n), capture_output=True, text=True,
                           encoding="utf-8", env=self.api.env())
        if r.returncode != 0:
            raise SlotError(f"slot {n} at {at}: sync failed: {(r.stderr or r.stdout).strip()}")
        self.settle(n)

    def reconcile(self, n: int) -> None:
        """A branch switch restored a tracked echo-generated file from its index (the checked-out branch's own
        old hook): record the restored hashes in the clone's sync registry, so that checkout's sync does not call
        it changed since echo wrote it. A local edit differs from the index and stays refused by sync."""
        p = self.path(n)
        reg_path = Path(self.git("rev-parse", "--absolute-git-dir", cwd=p)) / "echo" / "sync.json"
        if not reg_path.is_file():
            return
        try:
            registry = json.loads(reg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(registry, dict):
            return
        changed = False
        for rel, rec in registry.items():
            if not isinstance(rec, dict):
                continue
            file = p / rel
            if not file.is_file() or not self.git("ls-files", "--", rel, cwd=p):
                continue  # untracked (ignored) generated file: local content is not Git's restoration
            if self.git("status", "--porcelain", "--untracked-files=no", "--", rel, cwd=p):
                continue  # a local or staged edit: sync keeps refusing it
            try:
                body = file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if "whole" in rec:
                want = _sha(body)
                if rec.get("whole") != want:
                    rec["whole"] = want
                    changed = True
            elif isinstance(rec.get("fragments"), dict):
                for key in list(rec["fragments"]):
                    cur = _current_fragment(body, key)
                    if cur is None:
                        continue
                    want = _sha(cur)
                    if rec["fragments"].get(key) != want:
                        rec["fragments"][key] = want
                        changed = True
        if changed:
            tmp = reg_path.with_name(f".sync.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(registry, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
            os.replace(tmp, reg_path)

    def tidy(self, n: int) -> None:
        """A free slot carries nobody's work (release refuses uncommitted files without --force, which drops them):
        same-blob rewrites are settled and untracked files git does not ignore go, so a slot left by another echo or
        checkout is taken again. Ignored files stay: the preparation's caches (slots:created). Modified tracked files
        stay too: the slot is then refused as dirty."""
        self.settle(n)
        self.git("clean", "-q", "-f", "-d", cwd=self.path(n))

    def settle(self, n: int) -> None:
        """sync rewrites the tracked agent files of the checkout with the text they hold, but with LF: under
        core.autocrlf git, which checked them out with CRLF, calls them modified though their blob is the index's.
        Those entries are refreshed (`add` of the same blob stages nothing), so the slot handed out is clean; a file
        whose blob differs stays a change."""
        p = self.path(n)
        for line in self.git("status", "--porcelain", "--untracked-files=no", cwd=p).splitlines():
            if line[:2] != " M":
                continue
            rel = line[3:].strip('"')
            if self.git("hash-object", "--", rel, cwd=p) == self.git("rev-parse", f":{rel}", cwd=p, check=False):
                self.git("add", "--", rel, cwd=p)

    def payload(self, n: int | None, path: Path, **more) -> dict:
        return {"slot": n, "path": str(path), "main": str(self.main), **more}

    def veto(self, point: str, payload: dict) -> list[str]:
        """The refusals of a slots point, as `<id>: <reason>`. Its handlers run outside the slot's guard (a writer
        they start takes it itself) with ECHO_SLOT_EXPECT naming the reservation."""
        saved = {k: os.environ.get(k) for k in (state.GUARD_ENV, state.EXPECT_ENV)}
        os.environ.pop(state.GUARD_ENV, None)
        os.environ.pop(state.EXPECT_ENV, None)
        if payload.get("reservation"):
            os.environ[state.EXPECT_ENV] = payload["reservation"]
        try:
            self.api.point(f"slots:{point}").veto(payload)
            return []
        except echo_api.Refused as e:
            return [f"{cid}: {why}" for cid, why in e.reasons]
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def prepare(self, n: int) -> None:
        """slots:created; the `preparing` marker keeps a reserve or a second prepare off the slot while it runs."""
        self.ready(n).unlink(missing_ok=True)
        marker = self.preparing(n)
        marker.write_text("", encoding="utf-8")
        try:
            errors = self.veto("created", self.payload(n, self.path(n)))
            if errors:
                raise Unprepared(f"slot {n} is not prepared, slots:created refused:\n" + "\n".join(errors))
        finally:
            marker.unlink(missing_ok=True)
        self.ready(n).write_text("", encoding="utf-8")

    def current(self) -> int:
        s = state.containing(self.api)
        if s is None:
            raise SlotError(f"not inside a slot: {self.api.project.root} (slots are in {self.root})")
        return s.number


def prepare_worktree(api, path: Path) -> None:
    """Prepare another worktree of the clone like a slot (slots:created with slot null): a merge's worktree."""
    s = Slots(api)
    errors = s.veto("created", s.payload(None, Path(path)))
    if errors:
        raise SlotError(f"{path} is not prepared, slots:created refused:\n" + "\n".join(errors))


# commands' work ------------------------------------------------------------------------------------------------------

def init(s: Slots) -> None:
    base = branches.base(s.api)
    failed = []
    for n in range(1, s.count + 1):
        try:
            path = s.make(n, base)
            if not s.ready(n).exists():
                s.prepare(n)
            print(f"slot {n}: {path}")
        except Unprepared as e:
            failed.append(str(e))
    if failed:
        raise SlotError("\n".join(failed))


def prepare(s: Slots, only: int | None) -> None:
    failed = []
    for n in [only] if only else range(1, s.count + 1):
        if not s.made(n):
            print(f"slot {n}: not created, `init` makes it")
            continue
        slot = s.slot(n)
        try:
            with slot.locked(wait=0):  # claim the preparation; a handler writes the slot under its own guard
                if slot.read() is not None:
                    if only:
                        raise SlotError(f"slot {n} is reserved; prepare it when it is free")
                    print(f"slot {n}: reserved, skipped")
                    continue
                if s.preparing(n).exists():
                    print(f"slot {n}: being prepared, skipped")
                    continue
                s.preparing(n).write_text("", encoding="utf-8")
        except state.Unverifiable as e:
            msg = f"slot {n}: {e}; `{CMD} release --slot {n} --force` recovers it"
            if only:
                raise SlotError(msg) from None
            print(msg)
            continue
        except echo_api.Busy:
            print(f"slot {n}: busy, skipped")
            continue
        try:
            s.prepare(n)
            print(f"slot {n}: prepared")
        except Unprepared as e:
            failed.append(str(e))
    if failed:
        raise SlotError("\n".join(failed))


def status(s: Slots) -> None:
    tags = s.tags()
    for n in range(1, s.count + 1):
        where = s.path(n) if s.path(n).exists() else "(not created)"
        try:
            h = s.holder(n)
        except state.Unverifiable as e:
            h, who = None, f"reservation unreadable ({e}); `{CMD} release --slot {n} --force` recovers it"
        else:
            who = f"reserved: {h['task']} on {h['branch'] or h['base']} since {h['time']}" if h else "free"
        if h:
            for _, note in s.api.point("slots:note").call({"slot": n, "task": h["task"], "branch": h["branch"]}):
                if note:
                    who += f", {note}"
        if s.path(n).exists() and not s.ready(n).exists():
            who += ", not prepared"
        tag = "" if tags[n] == [WORK_TAG] else f" [{' '.join(tags[n]) or 'no tag'}]"
        print(f"slot {n}{tag}: {who}  {where}")


def chosen_tag(tag: str | None) -> str:
    tag = tag or os.environ.get(TAG_ENV) or WORK_TAG
    if not TAG_RE.match(tag):
        raise SlotError(f"bad slot tag {tag!r}: letters, digits, _ -")
    return tag


def none_free(s: Slots, tag: str, numbers: list[int], why: str) -> SlotError:
    if not numbers:
        return SlotError(f"no slot has the tag {tag} (the slots setting tags gives it some)")

    def taken(n: int) -> str | None:
        try:
            h = s.holder(n)
        except state.Unverifiable:
            return "unreadable"
        return h["task"] if h else None

    taken_by = ", ".join(f"{n}: {t}" for n in numbers if (t := taken(n)))
    of = "" if tag == WORK_TAG else f" of the tag {tag}"
    return SlotError(f"all slots{of} are taken, the task cannot start now" + (f" ({taken_by})" if taken_by else "")
                     + why)


def _rollback(s: Slots, slot: state.Slot, ident: str, branch: str = "", delete_branch: bool = False) -> None:
    """Undo a reservation only while the slot still holds `ident`."""
    try:
        with slot.locked():
            try:
                if state.identity(slot.read()) != ident:
                    return
            except state.Unverifiable:
                return  # damaged: left for `release --force`
            if slot.path.exists():
                s.git("switch", "-q", "--detach", cwd=slot.path, check=False)
                if delete_branch and branch:
                    s.git("branch", "-q", "-D", branch, cwd=slot.path, check=False)
            slot.drop()
    except echo_api.EchoError:
        pass  # a later release settles it


def reserve(s: Slots, task: str, branch: str | None, base_branch: str | None = None, detach: str | None = None,
            tag: str | None = None) -> Path:
    """A free prepared slot of the tag for the task, on branch B (default task/TASK) from the dev branch (or
    BASE); a B on origin (without origin: a local one) is continued. -> the slot's path."""
    if not TASK_RE.match(task):
        raise SlotError(f"bad task name {task!r}: letters, digits, . _ - /")
    tag = chosen_tag(tag)
    if detach:
        return borrow(s, task, detach, tag)
    branch = branch or f"task/{task}"
    origin = branches.has_origin(s.api)
    if base_branch:
        base = branches.fetch(s.api, base_branch, "base") if origin else base_branch
    else:
        base = branches.base(s.api)
    remote = origin and bool(s.git("ls-remote", "--heads", "origin", branch, check=False))
    if remote:
        s.git("fetch", "-q", "origin", branch)
    local = not remote and bool(s.git("branch", "--list", branch))
    held, unfit, numbers = [], [], s.tag_slots.get(tag, [])  # held: may free up, worth waiting; unfit: will not
    for n in numbers:
        slot = s.slot(n)
        info = {"id": state.new_id(), "task": task, "branch": branch, "base": base, "time": now()}
        try:
            with slot.locked(wait=0):  # a busy candidate is skipped, never waited for while a later one is free
                if s.preparing(n).exists():
                    held.append(f"slot {n} is being prepared")
                    continue
                if not slot.claim(info):
                    held.append("")  # reserved: none_free names its holder
                    continue
        except echo_api.Busy:
            held.append(f"slot {n} is busy")
            continue
        try:  # outside the guard: a handler that writes the slot takes the guard itself with this id
            path = s.make(n, base)
            s.tidy(n)
            if s.dirty(n):
                raise Unprepared(f"slot {n} has uncommitted changes")
            if remote:
                s.git("switch", "-q", "-C", branch, f"origin/{branch}", cwd=path)
            elif local:
                s.git("switch", "-q", branch, cwd=path)
            else:
                s.git("switch", "-q", "-c", branch, base, cwd=path)
            if base_branch:
                s.git("config", prmod.BASE_KEY.format(branch), base_branch, cwd=path)
            s.tidy(n)  # what the last checkout ignored and this one does not (echo 1's _echo/ files)
            s.sync(n, branch)  # the agent files of the checkout the task gets, by its own client
            if not s.ready(n).exists():
                s.prepare(n)
        except echo_api.EchoError as e:
            _rollback(s, slot, info["id"], branch, delete_branch=not local)
            if isinstance(e, Unprepared):
                unfit.append(str(e))
                continue
            raise
        errors = s.veto("reserved", s.payload(n, path, task=task, branch=branch, reservation=info["id"]))
        if errors:
            _rollback(s, slot, info["id"], branch, delete_branch=not local)
            raise SlotError(f"slot {n} not reserved, slots:reserved refused:\n" + "\n".join(errors))
        print(f"reserved slot {n} for {task}: branch {branch} "
              + (f"continued from origin/{branch}" if remote else "continued" if local else f"from {base}"))
        print(f"work only in: {path}")
        return path
    why = [x for x in held + unfit if x]
    if numbers and not held:
        of = "" if tag == WORK_TAG else f" of the tag {tag}"
        raise SlotError(f"no slot{of} can take the task, none is taken (waiting will not help): " + "; ".join(why))
    raise none_free(s, tag, numbers, "; " + "; ".join(why) if why else "")


def borrow(s: Slots, task: str, commit: str, tag: str = WORK_TAG) -> Path:
    """A free slot of the tag at COMMIT, detached; only one made and prepared already (making one may take long)."""
    return borrow_reserved(s, task, commit, tag)[0]


def borrow_reserved(s: Slots, task: str, commit: str, tag: str = WORK_TAG,
                    reservation: str | None = None) -> tuple[Path, str]:
    """As borrow, and the id of the reservation it made: release with expected=that id frees only this borrow.
    RESERVATION: the id to reserve under (unique, made by the caller), so a caller that saved it before borrowing can
    find and give back the slot of a borrow it was stopped in; None makes a new one."""
    numbers = s.tag_slots.get(tag, [])
    ident = reservation or state.new_id()
    for n in numbers:
        path = s.path(n)
        if not s.made(n) or not s.ready(n).exists():
            continue
        slot = s.slot(n)
        info = {"id": ident, "task": task, "branch": "", "base": commit, "time": now()}
        try:
            with slot.locked(wait=0):
                if s.preparing(n).exists() or not slot.claim(info):  # claimed before switching: one borrow a tree
                    continue
                if s.dirty(n) or subprocess.run(["git", "switch", "-q", "--detach", commit], cwd=path,
                                                capture_output=True).returncode != 0:
                    slot.drop()
                    continue
        except echo_api.Busy:
            continue
        if s.veto("reserved", s.payload(n, path, task=task, branch="", reservation=info["id"])):
            _rollback(s, slot, info["id"])
            continue
        print(f"reserved slot {n} for {task}: at {commit}")
        print(f"work only in: {path}")
        return path, info["id"]
    raise none_free(s, tag, numbers, " (no free prepared slot)")


def release(s: Slots, n: int, force: bool, delete_branch: bool = False, expected: str | None = None,
            expect: tuple[str, str] | None = None) -> int:
    """Free slot N. `expected`: the reservation id it must still hold; `expect` (task, branch): the reservation a
    stale caller means, another one (or a free slot) is left and reported. -> 0 released, 3 not that one (left)."""
    slot = s.slot(n)
    with slot.locked():  # a writer holds it: this waits until its write is done
        try:
            h = slot.read()
        except state.Unverifiable as e:
            if expected is not None:
                raise SlotError(f"{e}; cannot verify it holds the expected reservation, not releasing") from None
            if not force:
                raise SlotError(f"{e}; `release --force` discards the damaged reservation") from None
            h = None
        if expect is not None:
            if h is None:
                print(f"slot {n} is free, not {expect[0]} on {expect[1]}: left it")
                return 3
            if (h["task"], h["branch"]) != expect:
                print(f"slot {n} is reserved for {h['task']} on {h['branch']}, not {expect[0]} on {expect[1]}: left it")
                return 3
        if h is None and not force:
            raise SlotError(f"slot {n} is not reserved")
        if expected is not None and (h is None or state.identity(h) != expected):
            raise SlotError(f"slot {n} does not hold the expected reservation now; not releasing it")
        if slot.path.exists():
            if s.dirty(n):
                if not force:
                    raise SlotError(f"slot {n} has uncommitted changes; commit them or use --force to discard")
                s.git("reset", "-q", "--hard", cwd=slot.path)
                s.git("clean", "-q", "-fdx", cwd=slot.path)
            s.git("switch", "-q", "--detach", cwd=slot.path)
        if h is None:  # damaged and forced: nothing to call back
            slot.drop()
    ident = state.identity(h)
    if ident:
        # the record still names the outgoing reservation: nobody takes the slot while its handlers run
        errors = s.veto("released", s.payload(n, slot.path, task=h["task"], branch=h["branch"], reservation=ident))
        if errors:
            print("warning: slots:released refused (the slot is free):\n" + "\n".join(errors), file=sys.stderr)
        with slot.locked():
            try:
                same = state.identity(slot.read()) == ident
            except state.Unverifiable:
                same = False
            if same:  # a delayed release never removes a new reservation
                if delete_branch and h["branch"] and slot.path.exists():
                    s.git("branch", "-q", "-D", h["branch"], cwd=slot.path)
                slot.drop()
    print(f"released slot {n}" + ("" if delete_branch or h is None or not h["branch"]
                                  else f"; branch {h['branch']} kept"))
    return 0


# contributions -------------------------------------------------------------------------------------------------------

def pr_start(api, payload) -> None:
    """pr:start: a slot for the task, its branch made there."""
    reserve(Slots(api), payload["task"], payload["branch"], payload["base"])


def pr_after(api, payload) -> None:
    """pr:after: a PR opened from a slot frees it and deletes the local branch (it lives on origin). Only the
    reservation of the PR's branch, read here and held to by its id: a later one is never freed."""
    if os.environ.get(KEEP_ENV) == "1":
        return
    slot = state.containing(api)
    if slot is None:
        return
    try:
        h = slot.read()
    except state.Unverifiable as e:
        print(f"slots: {e}; slot {slot.number} not released", file=sys.stderr)
        return
    if h is None or h["branch"] != payload["branch"]:
        return
    try:
        release(Slots(api), slot.number, force=False, delete_branch=True, expected=state.identity(h))
    except SlotError as e:
        print(f"slots: slot {slot.number} kept: {e}; `{CMD} release` frees it", file=sys.stderr)


def commit_guard(api, payload) -> None:
    """core:git-pre-commit: a commit in a slot needs the slot reserved and on its task's branch."""
    slot = state.containing(api)
    if slot is None:
        return
    try:
        h = slot.read()
    except state.Unverifiable as e:
        raise api.Refuse(f"slot {slot.number}: {e}; `{CMD} release --slot {slot.number} --force` recovers it, "
                         "then reserve it")
    if h is None:
        raise api.Refuse(f"slot {slot.number} is not reserved: `python _echo/client/echo.py pr start <task>` first")
    branch = api.git("branch", "--show-current", check=False)
    if branch != h["branch"]:
        raise api.Refuse(f"slot {slot.number} is reserved for {h['branch'] or 'a detached HEAD'}, but the commit "
                         f"is on {branch or 'a detached HEAD'}")
