"""Slots: N prepared git worktrees that tasks reserve. Run through `python _echo/echo.py run slots ...`.

  init                         create the missing slots (prepared worktrees), detached at the dev branch
  status                       list slots, who holds them and the slot scripts; a slot reserved for TASK `<id>` or
                               `t<id>` of a suspended chain (bundle tasks, `run tasks chain ID suspend`) shows "held
                               by suspended chain": its branch and worktree live there until the chain resumes
  prepare [--slot N]           run the `echo:slot-created` scripts again on free slots (after adding a script)
  reserve TASK [--branch B] [--base BASE]
                               take a free slot, start branch B (default task/TASK) from the current dev branch (or
                               BASE); a branch B that exists on origin (without one: locally) is continued
  reserve TASK --detach COMMIT take a free slot that is made and prepared already, at COMMIT without a branch
                               (borrowed for a while, e.g. to run tests in parallel)
  release [--slot N] [--force] free a slot without a PR; the branch stays
  after-pr                     bound to `echo:post-pr`: a PR opened from a slot frees it
  count [N]                    print the slot count, or set it (kept in _echo/config.json)
  tags [TAG SLOTS]             print each slot's tags, or give TAG to SLOTS: `all`, `none` (removes the tag) or
                               numbers and ranges, `1-10,12` (kept in _echo/config.json)

Tags: a slot carries any number of them; a tag names who may take the slot. Work is the tasks' tag: every slot
carries it unless "slot_tags" names its slots. "slot_tags" in _echo/config.json: tag -> "all" or a list of slot
numbers; {"ARC": "all", "Work": [1, 2, 3]}: every slot is ARC's, slots 1-3 are also the tasks', the rest only ARC's.
`reserve` takes a free slot carrying its tag: --tag, else ECHO_SLOT_TAG, else Work; a test run started in a slot
borrows its parallel slots (`reserve --detach`) of the same tag when ECHO_SLOT_TAG says so. A slot shared by tags
goes to whoever reserves it first.

Slots live next to the repo: <repo>/../<repo-name>.slots/<n>. Their count is `slots` in _echo/config.json (`count N`),
else a line `echo-slots: N` in the root CLAUDE.md or AGENTS.md (default 3). Who holds a slot is kept in
<git-common-dir>/echo-slots/<n>.json, with a fresh opaque `id` per reserve or borrow; a per-slot OS guard
(`<n>.guard`, echo_lib.slots) serializes reserve, borrow and release against the compressions reading or writing the
slot. On reserve, `release` and `borrow`, `run slots`; a busy guard is an error, never a silent wait forever.
`pr start` (the `pr` bundle) calls `reserve`; `pr open` from a slot frees it through `after-pr`, unless
ECHO_PR_KEEP_SLOT=1 (a script that will send the same session back to the slot keeps it).

Slot scripts: the project's own steps, bound with `python _echo/echo.py trigger add <trigger> scripts/<x>.py`.
They run inside the slot and get ECHO_SLOT, ECHO_SLOT_PATH, ECHO_MAIN_PATH (and ECHO_TASK, ECHO_BRANCH on
reserve / release).
  echo:slot-created   once per slot, when its worktree is made (copy local configs, install dependencies, warm
                      caches). A failure leaves the slot unprepared: it is not given to tasks, and the next
                      `reserve`, `init` or `prepare` runs the scripts again. Slots are never deleted.
  echo:slot-reserved  on every reserve, after the task branch is made. A failure frees the slot again.
  echo:slot-released  on every release (by hand or after a PR). A failure is a warning; the slot is freed.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pr  # noqa: E402  (bundle pr: slots includes it)
from echo_lib.errors import EchoError  # noqa: E402
try:
    from echo_lib import slots as slotstate  # noqa: E402  (a core newer than this bundle)
except ImportError:  # the core is older: `main` says how to update it, never a traceback
    slotstate = None

DEFAULT_COUNT = 3
COUNT_RE = re.compile(r"^\s*echo-slots:\s*(\d+)\s*$", re.M)
TASK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
TASK_ID_RE = re.compile(r"^t?(\d+)$")  # a slot reserved for TASK "t138" or "138" is held for task 138 of the task system
SLOT_EVENTS = ("echo:slot-created", "echo:slot-reserved", "echo:slot-released")
WORK_TAG = "Work"  # the tasks' tag: every slot carries it unless slot_tags names its slots
TAG_ENV = "ECHO_SLOT_TAG"  # the tag `reserve` takes without --tag
TAG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")


class SlotError(Exception):
    pass


class Unprepared(SlotError):
    """The slot cannot be given to a task now; `reserve` tries the next one."""


def git(*args: str, cwd: Path, check: bool = True) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    if check and r.returncode != 0:
        raise SlotError(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


class Repo:
    def __init__(self, cwd: Path):
        self.cwd = cwd
        first = git("worktree", "list", "--porcelain", cwd=cwd).splitlines()[0]
        self.main = Path(first.split(" ", 1)[1])
        self.common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=cwd))
        self.state = self.common / "echo-slots"
        self.root = self.main.parent / f"{self.main.name}.slots"

    def config(self) -> dict:
        from echo_lib.errors import EchoError
        from echo_lib.project import Project
        try:
            return Project(self.main).config()
        except EchoError as e:
            raise SlotError(str(e))

    def count(self) -> int:
        configured = self.config().get("slots")
        if configured is not None:
            if not isinstance(configured, int) or configured < 1:
                raise SlotError(f"_echo/config.json: slots must be a positive integer, not {configured!r}")
            return configured
        found = set()
        for name in ("CLAUDE.md", "AGENTS.md"):
            p = self.main / name
            if p.exists():
                found.update(int(m) for m in COUNT_RE.findall(p.read_text(encoding="utf-8-sig")))
        if len(found) > 1:
            raise SlotError(f"CLAUDE.md / AGENTS.md disagree on echo-slots: {sorted(found)}")
        return found.pop() if found else DEFAULT_COUNT

    def tag_slots(self) -> dict[str, list[int]]:
        """Tag -> the slots carrying it, from "slot_tags" in _echo/config.json (checked); Work: all when not named."""
        raw = self.config().get("slot_tags") or {}
        if not isinstance(raw, dict):
            raise SlotError(f"_echo/config.json: slot_tags must be an object {{TAG: \"all\" or [slot numbers]}}, "
                            f"not {raw!r}")
        count = self.count()
        out = {WORK_TAG: list(range(1, count + 1))}
        for tag, v in raw.items():
            if not TAG_RE.match(tag):
                raise SlotError(f"_echo/config.json: slot_tags: bad tag {tag!r} (letters, digits, _ -)")
            if v == "all":
                out[tag] = list(range(1, count + 1))
                continue
            if not isinstance(v, list) or not v or any(not isinstance(n, int) or isinstance(n, bool) for n in v):
                raise SlotError(f"_echo/config.json: slot_tags: {tag} must be \"all\" or a list of slot numbers, not "
                                f"{v!r} (`run slots tags {tag} 1-3,5` sets it)")
            wrong = sorted({n for n in v if not 1 <= n <= count})
            if wrong:
                raise SlotError(f"_echo/config.json: slot_tags: {tag} names slots {wrong}, there are {count} "
                                f"(`run slots tags {tag} ...` sets it)")
            out[tag] = sorted(set(v))
        return out

    def tags(self) -> dict[int, list[str]]:
        """Slot number -> the tags it carries (sorted)."""
        out: dict[int, list[str]] = {n: [] for n in range(1, self.count() + 1)}
        for tag, numbers in sorted(self.tag_slots().items()):
            for n in numbers:
                out[n].append(tag)
        return out

    def numbers(self, tag: str) -> list[int]:
        return self.tag_slots().get(tag, [])

    def path(self, n: int) -> Path:
        return self.root / str(n)

    def lock(self, n: int) -> Path:
        return self.state / f"{n}.json"

    def ready(self, n: int) -> Path:
        return self.state / f"{n}.ready"

    def holder(self, n: int) -> dict | None:
        """The slot's validated reservation, or None when it is free; SlotError when it is unreadable."""
        try:
            return self.slot_state(n).read()
        except slotstate.Unverifiable as e:
            raise SlotError(str(e)) from None

    def slot_state(self, n: int):
        """The shared reservation object of slot `n` (its holder and its interprocess guard)."""
        if slotstate is None or not hasattr(slotstate, "Slot"):
            raise SlotError("echo's core is older than this slots bundle: `python echo.py install <project>` first")
        return slotstate.Slot(self.path(n), n, self.main, self.state.parent)

    def preparing(self, n: int) -> Path:
        return self.state / f"{n}.preparing"

    def has_origin(self) -> bool:
        return "origin" in git("remote", cwd=self.main).split()

    def dev_branch(self) -> str:
        """`branches.dev` in _echo/config.json, else the main branch."""
        try:
            return pr.project_branch(self.main, "dev")
        except pr.PrError as e:
            raise SlotError(str(e))

    def base(self, fetch: bool = True) -> str:
        """What a task branch starts from: the dev branch (origin's copy when there is origin)."""
        try:
            return pr.base(self.main, fetch)
        except pr.PrError as e:
            raise SlotError(str(e))

    def worktrees(self) -> set[Path]:
        lines = git("worktree", "list", "--porcelain", cwd=self.main).splitlines()
        return {Path(l.split(" ", 1)[1]).resolve() for l in lines if l.startswith("worktree ")}

    def ensure(self, n: int, base: str, prepare: bool = True) -> Path:
        """The slot's worktree, made if it is not, and prepared (its `echo:slot-created` scripts passed) when asked.
        `prepare=False` lets the caller keep its triggers out of the guard."""
        p = self.path(n)
        if p.resolve() not in self.worktrees():
            if p.exists():
                raise SlotError(f"{p} exists but is not a worktree of this repo")
            self.ready(n).unlink(missing_ok=True)
            self.root.mkdir(parents=True, exist_ok=True)
            git("worktree", "add", "-q", "--detach", str(p), base, cwd=self.main)
        self.write_local(n)
        if prepare and not self.ready(n).exists():
            self.prepare(n)
        return p

    def write_local(self, n: int) -> None:
        """Private mode: the slot's CLAUDE.local.md and agent skills (post-checkout also writes them)."""
        from echo_lib import local
        from echo_lib.project import Project
        local.ensure(Project(self.path(n)))

    def prepare(self, n: int) -> None:
        """Run `echo:slot-created`; the `preparing` marker keeps a reserve or a second prepare off the slot while it
        runs, and the trigger runs outside the guard so a hook may write the slot (the writer takes the guard)."""
        self.ready(n).unlink(missing_ok=True)
        self.state.mkdir(parents=True, exist_ok=True)
        marker = self.preparing(n)
        marker.write_text("", encoding="utf-8")
        try:
            errors = self.run_trigger(n, "echo:slot-created")
            if errors:
                raise Unprepared(f"slot {n} is not prepared, echo:slot-created failed:\n" + "\n".join(errors))
        finally:
            marker.unlink(missing_ok=True)
        self.ready(n).write_text("", encoding="utf-8")

    def run_trigger(self, n: int, trigger: str, task: str = "", branch: str = "",
                    reservation: str = "") -> list[str]:
        from echo_lib import triggers
        from echo_lib.project import Project
        os.environ.update({"ECHO_SLOT": str(n), "ECHO_SLOT_PATH": str(self.path(n)), "ECHO_MAIN_PATH": str(self.main),
                           "ECHO_TASK": task, "ECHO_BRANCH": branch})
        for name in (slotstate.GUARD_ENV, slotstate.EXPECT_ENV):
            os.environ.pop(name, None)  # this trigger is not under the guard: a nested writer takes it itself
        if reservation:
            os.environ[slotstate.EXPECT_ENV] = reservation
        return triggers.run(Project(self.path(n)), trigger, [])

    def scripts(self) -> list[str]:
        from echo_lib import triggers
        from echo_lib.project import Project
        return [b.line() for b in triggers.load(Project(self.main)) if b.trigger in SLOT_EVENTS]

    def current(self) -> int:
        top = Path(git("rev-parse", "--show-toplevel", cwd=self.cwd)).resolve()
        if top.parent != self.root.resolve() or not top.name.isdigit():
            raise SlotError(f"not inside a slot: {top} (slots are in {self.root})")
        return int(top.name)


def _dirty(path: Path) -> bool:
    return bool(git("status", "--porcelain", cwd=path))


def print_scripts(repo: Repo) -> None:
    lines = repo.scripts()
    if lines:
        print("slot scripts:\n" + "\n".join(f"  {l}" for l in lines))
    else:
        print("slot scripts: none; add one with `python _echo/echo.py trigger add echo:slot-created scripts/<x>.py`"
              " (also echo:slot-reserved, echo:slot-released; see `run slots --help`)")


def init(repo: Repo) -> None:
    base = repo.base()
    failed = []
    for n in range(1, repo.count() + 1):
        try:
            print(f"slot {n}: {repo.ensure(n, base)}")
        except Unprepared as e:
            failed.append(str(e))
    print_scripts(repo)
    if failed:
        raise SlotError("\n".join(failed))


def prepare(repo: Repo, only: int | None) -> None:
    failed = []
    for n in [only] if only else range(1, repo.count() + 1):
        if repo.path(n).resolve() not in repo.worktrees():
            print(f"slot {n}: not created, `init` makes it")
            continue
        slot = repo.slot_state(n)
        try:
            with slot.locked(wait=0):  # claim the preparation; a hook it runs writes the slot under its own guard
                h = slot.read()  # SlotError/Unverifiable below
                if h is not None:
                    if only:
                        raise SlotError(f"slot {n} is reserved; prepare it when it is free")
                    print(f"slot {n}: reserved, skipped")
                    continue
                if repo.preparing(n).exists():
                    print(f"slot {n}: being prepared, skipped")
                    continue
                repo.state.mkdir(parents=True, exist_ok=True)
                repo.preparing(n).write_text("", encoding="utf-8")
        except slotstate.Unverifiable as e:
            msg = f"slot {n}: {e}; `run slots release --slot {n} --force` recovers it"
            if only:
                raise SlotError(msg) from None
            print(msg)
            continue
        except EchoError:
            print(f"slot {n}: busy, skipped")
            continue
        try:
            repo.prepare(n)  # the marker is already set; `prepare` runs the triggers outside the guard
            print(f"slot {n}: prepared")
        except Unprepared as e:
            failed.append(str(e))
    if failed:
        raise SlotError("\n".join(failed))


def suspended_chains(repo: Repo) -> dict[int, list[int]]:
    """Task id -> roots of the suspended chains it is in. Asks the tasks bundle (`tasks.py chains --suspended`) when it
    is installed here; says so when it cannot answer."""
    script = HERE / "tasks.py"
    if not script.exists():
        return {}
    r = subprocess.run([sys.executable, str(script), "chains", "--suspended", "--json"], cwd=repo.main,
                       capture_output=True, text=True, encoding="utf-8", env={**os.environ, "ECHO_TASK_SCOPE": ""})
    try:
        chains = json.loads(r.stdout) if r.returncode == 0 else None
    except ValueError:
        chains = None
    if chains is None:
        print("slots: suspended chains unknown (`run tasks chains --suspended` failed; upgrade the tasks bundle?): "
              + (r.stderr.strip() or r.stdout.strip()), file=sys.stderr)
        return {}
    out: dict[int, list[int]] = {}
    for c in chains:
        for t in c["tasks"]:
            out.setdefault(t, []).append(c["root"])
    return out


def status(repo: Repo) -> None:
    holders = {}
    for n in range(1, repo.count() + 1):
        try:
            holders[n] = repo.holder(n)
        except SlotError as e:
            holders[n] = e
    named = any(h and not isinstance(h, SlotError) and TASK_ID_RE.match(h["task"]) for h in holders.values())
    suspended = suspended_chains(repo) if named else {}  # no process for slots no task of the task system holds
    tags = repo.tags()
    for n in range(1, repo.count() + 1):
        h = holders[n]
        where = repo.path(n) if repo.path(n).exists() else "(not created)"
        if isinstance(h, SlotError):
            who = f"reservation unreadable ({h}); `run slots release --slot {n} --force` recovers it"
        elif h:
            who = f"reserved: {h['task']} on {h['branch']} since {h['time']}"
        else:
            who = "free"
        m = TASK_ID_RE.match(h["task"]) if h and not isinstance(h, SlotError) else None
        if m and int(m.group(1)) in suspended:
            who += ", held by suspended chain " + " ".join(f"#{r}" for r in suspended[int(m.group(1))])
        if repo.path(n).exists() and not repo.ready(n).exists():
            who += ", not prepared"
        tag = "" if tags[n] == [WORK_TAG] else f" [{' '.join(tags[n]) or 'no tag'}]"
        print(f"slot {n}{tag}: {who}  {where}")
    print_scripts(repo)


def chosen_tag(tag: str | None) -> str:
    tag = tag or os.environ.get(TAG_ENV) or WORK_TAG
    if not TAG_RE.match(tag):
        raise SlotError(f"bad slot tag {tag!r}: letters, digits, _ -")
    return tag


def none_free(repo: Repo, tag: str, numbers: list[int], why: str) -> SlotError:
    if not numbers:
        return SlotError(f"no slot has the tag {tag} (`run slots tags {tag} SLOTS` gives it some)")

    def taken(n: int) -> str | None:
        try:
            h = repo.holder(n)
        except SlotError:
            return "unreadable"
        return h["task"] if h else None

    taken_by = ", ".join(f"{n}: {t}" for n in numbers if (t := taken(n)))
    of = "" if tag == WORK_TAG else f" of the tag {tag}"
    return SlotError(f"all slots{of} are taken, the task cannot start now"
                     + (f" ({taken_by})" if taken_by else "") + why)


def _rollback(repo: Repo, slot, ident: str, branch: str = "", delete_branch: bool = False) -> None:
    """Undo a reservation only while the holder still holds `ident`: a nested writer may still own it."""
    try:
        with slot.locked():
            try:
                data = slot.read()
            except slotstate.Unverifiable:
                return  # damaged: leave it for `release --force`
            if slot.identity(data) != ident:
                return
            path = repo.path(slot.number)
            if path.exists():
                git("switch", "-q", "--detach", cwd=path, check=False)
                if delete_branch and branch:
                    git("branch", "-q", "-D", branch, cwd=path, check=False)
            repo.lock(slot.number).unlink(missing_ok=True)
    except EchoError:
        pass  # a writer holds it: its own rollback or a later release settles it


def reserve(repo: Repo, task: str, branch: str | None, base_branch: str | None = None,
            detach: str | None = None, tag: str | None = None) -> None:
    if not TASK_RE.match(task):
        raise SlotError(f"bad task name {task!r}: letters, digits, . _ - /")
    tag = chosen_tag(tag)
    if detach:
        return borrow(repo, task, detach, tag)
    branch = branch or f"task/{task}"
    if base_branch:
        if repo.has_origin():
            git("fetch", "-q", "origin", base_branch, cwd=repo.main)
            base = f"origin/{base_branch}"
        else:
            base = base_branch
    else:
        base = repo.base()
    remote = repo.has_origin() and git("ls-remote", "--heads", "origin", branch, cwd=repo.main, check=False)
    if remote:
        git("fetch", "-q", "origin", branch, cwd=repo.main)
    local = not remote and bool(git("branch", "--list", branch, cwd=repo.main))  # no origin: the local one goes on
    repo.state.mkdir(parents=True, exist_ok=True)
    skipped, numbers = [], repo.numbers(tag)
    for n in numbers:
        slot = repo.slot_state(n)
        info = {"guard": 1, "id": slotstate.new_id(), "task": task, "branch": branch, "base": base,
                "time": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        try:
            with slot.locked(wait=0):  # a busy candidate is skipped, never waited for while a later one is free
                if repo.preparing(n).exists():
                    skipped.append(f"slot {n} is being prepared")
                    continue
                if not slot.claim(info):
                    continue
        except EchoError:
            skipped.append(f"slot {n} is busy")
            continue
        # the triggers run outside the guard: a hook that writes the slot takes the guard itself with this id
        try:
            path = repo.ensure(n, base, prepare=False)
            if not repo.ready(n).exists():
                repo.prepare(n)
            if _dirty(path):
                raise Unprepared(f"slot {n} has uncommitted changes")
            if remote:
                git("switch", "-q", "-C", branch, f"origin/{branch}", cwd=path)
            elif local:
                git("switch", "-q", branch, cwd=path)
            else:
                git("switch", "-q", "-c", branch, base, cwd=path)
            if base_branch:
                git("config", f"branch.{branch}.echo-base", base_branch, cwd=path)
        except SlotError as e:
            _rollback(repo, slot, info["id"], branch, delete_branch=not local)
            if isinstance(e, Unprepared):
                skipped.append(str(e))
                continue
            raise
        errors = repo.run_trigger(n, "echo:slot-reserved", task, branch, reservation=info["id"])
        if errors:
            _rollback(repo, slot, info["id"], branch, delete_branch=not local)
            raise SlotError(f"slot {n} not reserved, echo:slot-reserved failed:\n" + "\n".join(errors))
        print(f"reserved slot {n} for {task}: branch {branch} "
              + (f"continued from origin/{branch}" if remote else "continued" if local else f"from {base}"))
        print(f"work only in: {path}")
        return
    raise none_free(repo, tag, numbers, "; " + "; ".join(skipped) if skipped else "")


def borrow(repo: Repo, task: str, commit: str, tag: str = WORK_TAG) -> None:
    """A free slot of the tag at COMMIT (detached); only one already made and prepared: making one may take long."""
    repo.state.mkdir(parents=True, exist_ok=True)
    trees = repo.worktrees()
    numbers = repo.numbers(tag)
    for n in numbers:
        path = repo.path(n)
        if path.resolve() not in trees or not repo.ready(n).exists():
            continue
        slot = repo.slot_state(n)
        info = {"guard": 1, "id": slotstate.new_id(), "task": task, "branch": "", "base": commit,
                "time": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        try:
            with slot.locked(wait=0):
                if repo.preparing(n).exists():
                    continue
                if not slot.claim(info):  # claim before switching: no two borrows switch the same tree
                    continue
                if _dirty(path) or subprocess.run(["git", "switch", "-q", "--detach", commit], cwd=path,
                                                  capture_output=True).returncode != 0:
                    repo.lock(n).unlink(missing_ok=True)
                    continue
        except EchoError:
            continue
        errors = repo.run_trigger(n, "echo:slot-reserved", task, "", reservation=info["id"])
        if errors:
            _rollback(repo, slot, info["id"])
            continue
        print(f"reserved slot {n} for {task}: at {commit}")
        print(f"work only in: {path}")
        return
    raise none_free(repo, tag, numbers, " (no free prepared slot)")


def release(repo: Repo, n: int, force: bool, delete_branch: bool = False, expected: str | None = None,
            expect: tuple[str, str] | None = None) -> int:
    """Free slot N. `expected` is the reservation id a queued release must still find (a nested writer's own id); an
    `expect` (task, branch) names the reservation a stale caller means: another task's slot, or a free one, is left
    untouched and reported with exit code 3. -> 0: released; 3: not that reservation (left)."""
    slot = repo.slot_state(n)
    path = repo.path(n)
    try:
        with slot.locked():  # a writer holds it: this waits until its own guard is done
            try:
                h = slot.read()
            except slotstate.Unverifiable as e:
                if not force:
                    raise SlotError(f"{e}; `release --force` discards the damaged reservation") from None
                h = None  # --force recovers a damaged holder
            if expect is not None:
                if h is None:
                    print(f"slot {n} is free, not {expect[0]} on {expect[1]}: left it")
                    return 3
                if (h.get("task"), h.get("branch")) != expect:
                    print(f"slot {n} is reserved for {h.get('task')} on {h.get('branch')}, "
                          f"not {expect[0]} on {expect[1]}: left it")
                    return 3
            if h is None and not force:
                raise SlotError(f"slot {n} is not reserved")
            if expected is not None and h is not None and slot.identity(h) != expected:
                raise SlotError(f"slot {n} holds another reservation now; not releasing it")
            if path.exists():
                if _dirty(path):
                    if not force:
                        raise SlotError(f"slot {n} has uncommitted changes; commit them or use --force to discard")
                    git("reset", "-q", "--hard", cwd=path)
                    git("clean", "-q", "-fdx", cwd=path)
                git("switch", "-q", "--detach", cwd=path)
            if h is None:  # damaged and forced: no callback to bind; clear it now
                repo.lock(n).unlink(missing_ok=True)
    except EchoError as e:
        raise SlotError(str(e)) from None
    ident = slot.identity(h) if h is not None else None
    if ident:
        # the holder still names the outgoing reservation, so nobody can take the slot while its callback runs; a
        # nested write is bound to this id (ECHO_SLOT_EXPECT) and cannot land in the next owner's checkout
        errors = repo.run_trigger(n, "echo:slot-released", h["task"], h.get("branch") or "", reservation=ident)
        if errors:
            print("warning: echo:slot-released failed (the slot is free):\n" + "\n".join(errors), file=sys.stderr)
        try:
            with slot.locked():
                try:
                    data = slot.read()
                except slotstate.Unverifiable:
                    data = None
                if slot.identity(data) == ident:  # a delayed release must not remove a new reservation
                    if delete_branch and (h.get("branch") or "") and path.exists():
                        git("branch", "-q", "-D", h["branch"], cwd=path)
                    repo.lock(n).unlink(missing_ok=True)
        except EchoError as e:
            raise SlotError(str(e)) from None
    print(f"released slot {n}" + ("" if delete_branch or h is None or not h.get("branch")
                                  else f"; branch {h['branch']} kept"))
    return 0


def after_pr(repo: Repo) -> None:
    """`echo:post-pr`: a PR opened from a slot frees it and deletes the local branch (it lives on the remote). The
    expected reservation id comes from `pr open`; without it a delayed hook could free the next owner's slot."""
    if os.environ.get("ECHO_PR_KEEP_SLOT") == "1":
        return
    try:
        n = repo.current()
    except SlotError:
        return
    try:
        if repo.holder(n) is None:
            return
    except SlotError as e:
        print(f"slots: {e}; not releasing", file=sys.stderr)
        return
    expected = os.environ.get(slotstate.EXPECT_ENV) if slotstate is not None else None
    if not expected:
        print("slots: echo:post-pr did not name the reservation; release the slot by hand", file=sys.stderr)
        return
    release(repo, n, force=False, delete_branch=True, expected=expected)


def set_count(repo: Repo, n: int) -> None:
    from echo_lib.project import Project
    if n < 1:
        raise SlotError("the slot count must be at least 1")
    Project(repo.main).save_config({**repo.config(), "slots": n})
    print(f"slots: {n} (_echo/config.json; commit it)")


SLOTS_RE = re.compile(r"^\d+(-\d+)?(,\d+(-\d+)?)*$")


def parse_slots(spec: str) -> str | list[int] | None:
    """`all`, `none` (None) or numbers and ranges, `1-10,12`."""
    if spec in ("all", "none"):
        return None if spec == "none" else "all"
    if not SLOTS_RE.match(spec):
        raise SlotError(f"bad slots {spec!r}: `all`, `none` or numbers and ranges, e.g. 1-10,12")
    out: set[int] = set()
    for part in spec.split(","):
        a, _, b = part.partition("-")
        lo, hi = int(a), int(b or a)
        if lo > hi:
            raise SlotError(f"bad range {part!r}: from the lower number to the higher")
        out.update(range(lo, hi + 1))
    return sorted(out)


def set_tag(repo: Repo, tag: str, spec: str) -> None:
    from echo_lib.project import Project
    if not TAG_RE.match(tag):
        raise SlotError(f"bad slot tag {tag!r}: letters, digits, _ -")
    slots = parse_slots(spec)
    cfg = repo.config()
    tags = {k: v for k, v in (cfg.get("slot_tags") or {}).items() if k != tag}
    if slots is not None:
        tags[tag] = slots
    Project(repo.main).save_config({**cfg, "slot_tags": tags})
    try:
        repo.tag_slots()
    except SlotError:
        Project(repo.main).save_config(cfg)
        raise
    print(f"slot tags: {tags or 'none'} (_echo/config.json; commit it; `init` makes the slots not made yet)")
    print_tags(repo)


def print_tags(repo: Repo) -> None:
    for n, tags in repo.tags().items():
        print(f"slot {n}: {' '.join(tags) or 'no tag'}")


def main(argv: list[str] | None = None) -> int:
    if slotstate is None or not hasattr(slotstate, "guard") or not hasattr(slotstate, "new_id"):
        print("echo's core is older than this bundle: `python echo.py install <project>` first, then "
              "`python _echo/echo.py bundle upgrade`", file=sys.stderr)
        return 1
    p = argparse.ArgumentParser(prog="slots", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("status")
    s = sub.add_parser("prepare"); s.add_argument("--slot", type=int)
    s = sub.add_parser("reserve"); s.add_argument("task"); s.add_argument("--branch"); s.add_argument("--base")
    s.add_argument("--detach", metavar="COMMIT"); s.add_argument("--tag")
    s = sub.add_parser("release"); s.add_argument("--slot", type=int); s.add_argument("--force", action="store_true")
    s.add_argument("--expect-task", help="release only TASK's reservation (with --expect-branch)")
    s.add_argument("--expect-branch", help="release only the reservation on BRANCH (with --expect-task)")
    sub.add_parser("after-pr")
    s = sub.add_parser("count"); s.add_argument("n", nargs="?", type=int)
    s = sub.add_parser("tags"); s.add_argument("tag", nargs="?"); s.add_argument("slots", nargs="?")
    args = p.parse_args(argv)
    try:
        repo = Repo(Path.cwd())
        if args.cmd == "init":
            init(repo)
        elif args.cmd == "status":
            status(repo)
        elif args.cmd == "prepare":
            prepare(repo, args.slot)
        elif args.cmd == "reserve":
            reserve(repo, args.task, args.branch, args.base, args.detach, args.tag)
        elif args.cmd == "after-pr":
            after_pr(repo)
        elif args.cmd == "tags":
            if args.tag is None:
                print_tags(repo)
            elif args.slots is None:
                raise SlotError("usage: tags [TAG SLOTS]; SLOTS: all, none or numbers and ranges, e.g. 1-10,12")
            else:
                set_tag(repo, args.tag, args.slots)
        elif args.cmd == "count":
            if args.n is None:
                print(repo.count())
            else:
                set_count(repo, args.n)
        else:
            if (args.expect_task is None) != (args.expect_branch is None):
                raise SlotError("give both --expect-task and --expect-branch, or neither")
            expect = (args.expect_task, args.expect_branch) if args.expect_task is not None else None
            code = release(repo, args.slot or repo.current(), args.force, expect=expect)
            if code:
                return code
    except SlotError as e:
        print(f"slots: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
