"""ARC (auto revert check): runs given tests at a given commit on the slots tagged ARC and says, per test, whether it
passed. It knows nothing of who asks or why.

Requests: the clone's store arc:requests (every worktree sees them), foreground N.json, background v2/N.json and
v3/N.json (budgeted and listing ones) {id, key, commit, tests, list, build, background, explicit, budget, tests_api,
state (queued, starting, running, done), made, tries, slot, path, claiming, reservation, cleanup, started, ended,
results {ID: passed | failed | too-slow | timeout | missing}, listed, error, waits, log, holds, kept}; N.log the
run's output.
`reservation` is the borrow's id: releasing the slot (completion, lost recovery, or rollback) checks it and never
frees a holder that is another reservation or unreadable; a failed cleanup stays in `cleanup` and is retried before
the request borrows again. `claiming` is that id saved before the borrow (a new uuid, kept while the request waits):
a dispatcher stopped between the borrow and saving the request starting leaves a slot held under it, which the next
claim of the request finds among the ARC slots and gives back (under the slot's guard, only while it still holds that
id) before borrowing again.
`build`: the set the requester ran on (a chain's): the tests run on it. `background` (a request without the key is
not): a sweep's tests, which yield to every other request. A background request also has a top-level N.json
reservation in state done saying it is queued for v2: older dispatchers read only top-level files, so they cannot
start it and their numbered allocation counts it; legacy foreground requests stay top-level and old copies still run
them. `explicit` (a repair request): the run is fresh (`tests run --force --allow-missing --report FILE`) and every
test's outcome comes from the run's report (passed, failed, too-slow, timeout, missing, skipped; `unknown` when the
report has no valid outcome for it), never assumed passed from silence. `budget` (explicit requests only; None: the
setting explicit_budget): the wall seconds that run gets, a finite number over 0, or `auto` (tests unit api 4): the
run sizes it from the tests it takes, at the request's commit (`tests run --budget auto`: their too-slow bounds, their
groups' preparation once and a margin), so a long group or a never-measured test is not killed as a timeout.
`list` (a listing request, no tests, tests unit api 4): the run is `tests list --json` in the slot at the commit (every
test but the perma red ones, its journal the clone's), its rows kept in N.rows.json (`arc rows N`) and their count in
`listed`: a caller learns the tests of a commit through ARC's slots and admission, as a run does; once it has them
saved, `arc rows N --drop` removes the rows (`dropped`: when). A request with a
budget or a listing one, foreground or background, lives in v3/ (and leaves the same done top-level reservation): a
dispatcher older than them reads v2/ and would run it wrongly, so it never sees one; the others stay where older
dispatchers run them. While such a request is queued and no dispatcher of this api serves (serve.json names the live
one, stamped within SEEN seconds), `show` and `list` say so in its waits: an older dispatcher holding the queue never starts it.
`tests_api` records the tests unit api of the build; explicit requests need api 3, and ordinary legacy requests keep
the old --id invocation.
`key` (optional, `[A-Za-z0-9][A-Za-z0-9._-]*`, at most 120): the caller's idempotency key. Under the enqueue lock a
request with the key is looked up (keys/DIGEST.json, DIGEST the key's sha256, holds {key, id}: the file name is the
same on every file system, the exact key is compared) and returned instead of a new one, so a caller that retries
after a stop (or whose earlier `arc request` process outlived it) gets the one request; the same key for another
commit, tests, mode or budget is refused as a conflict.

Numbers: last.json {id} is the last number given (written under the enqueue lock after the request is saved); a new
request takes the next one above it and above the consecutive top-level N.json an older ARC copy left without it, so a
number is never given twice, even once its request is gone. The history is scanned once, when last.json is missing:
each round writes last.json again under the enqueue lock when it says another number (missing, or an older copy's).

Retention, opted into by the caller: `holds` {NAME: released} names who waits for the result (`arc request --hold
NAME`, also on a request its key returns; `arc hold N NAME`) and when each let go (`arc release N NAME`: the time;
None while it waits). A hold `task:ID` (ID a task number) lets go by itself once that task is finished (done, dropped
or closed, or there is no such task). A finished request (done, no slot left to give back) that ended longer ago than
the setting `retention` (seconds; 0 keeps everything) goes with all its files (N.json, its v2/v3 record, N.log,
N.exec.log, N.rows.json, its key's entry when that names it, its lock files) once every hold it has let go; `show N`
and `show --key K` then say "no such request", as for a number or a key never given. `kept` (sticky): a caller got
the number without declaring a hold (it made the request with none, or its key returned it to an ask with none), so
nothing says that caller stopped reading it: the request is kept for good, whatever holds come later; so is a record
of no holds (made before them). The arc task type holds its request (a new one, or one its field names) as
`task:ID`. Never the newest request: an older ARC copy gives the number above the highest top-level N.json, which
therefore always stays. A removal takes the enqueue lock, then the request's key: an ask with a key (and its hold)
and a removal never cross. The log, exec log and rows go first: one that cannot go yet (held open) leaves the request
whole, record and key, for the next pass; then its records, the top-level N.json, and its key's entry last (the
candidate's line keeps the key, so a pass stopped after the records still clears the entry).

The dispatcher's index (index.json, written only by the holder of `serve`, only when it changed) {seen, live, swept}:
`seen` the last number it took in, `live` the requests that may still need a dispatcher (not done, or a slot to give
back), `swept` the retention's last pass. A round reads the live requests and the numbers given since `seen`, never
the history: every request, an older copy's too, leaves a top-level N.json under the enqueue lock, so the numbers above
`seen` are all there is new. A missing or unreadable index is built again from the history once. The retention's
candidates are apart, in finished.log (a line `N ENDED [KEY]` each, appended under the key `finished` when a request
the retention may remove is seen finished, or a finished one is held): read only by its pass, at most every PRUNE
seconds, which rewrites it with the lines it keeps (held, too young, the newest, busy) and those appended meanwhile. An
append that fails is retried: a round keeps the request live and appends again at the next round; a hold (by
number, or with a key) says the error and appends again when it is given again.

serve (a runner service, runner:services) holds the store's key `serve` while it runs, and stamps serve.json {pid,
api, beat} every round: one dispatcher at a time (`arc tick` takes the same key). Each round (`tick`): a request whose run is gone is freed and queued again, TRIES
times at most, then an error; then the queued foreground ones in order go onto free slots tagged ARC (slots'
`borrow` at the commit); the oldest that gets none waits and `waits` says why (no slot tagged ARC: the slots setting
`tags` gives them). A background request starts only when no foreground one is queued, so a foreground request that
waits for a slot is never passed by one; it is then the same, in order, among the background ones. The check and the
change to starting are one step under request's enqueue lock; a slot borrowed for a background request is given back
if a foreground one arrived meanwhile. A background run is never preempted or killed: a foreground request waits for
the slot it frees. A started run is a detached `arc exec N`: it holds the store's key `run-N` while it runs, so a
running request whose key is free lost its run; one still starting after LOST seconds never got it. The run is
`tests run --id ...` for the slot's worktree on the request's set, with ECHO_SLOT_TAG=ARC (its parallel slots are ARC
ones too; a background run takes none: `--parallel 0`, so it never holds more than its one slot) and without
ECHO_TESTS_NOT (the ids are the selection); a test it names on a `RESULT: ID` line (failed, too-slow, timeout,
missing) has that result, every other one passed; a run that fails naming none of them is the request's error. The
slot is freed at the end, only while it still holds the request's reservation.

Task type `arc` (agent tag arc): fields `tests` (ids), `commit`, `callback` (a command `[unit, command, args...]`). Its
prepare queues the request (field `request`; a foreground one, held `task:ID`) and answers `wait` while it is not done;
bad fields or a commit that is none answer `block`. Then a script agent runs (`arc show N`: the request into the run's
log) and the finish hands the results to the callback, JSON {task, request} on stdin: it passes, its output and the
summary are the task's result and the task is done; it fails, or the request has an error, the task is blocked (the
callback is not called then). Opened again after an error, the task queues a new request."""
import contextlib
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from echo import api as echo_api
from echo_ext.slots import slots as slots_
from echo_ext.tasks.store import RUN_ENV, SCOPE_ENV, Store as Tasks, TaskError

TAG = "ARC"
TYPE = "arc"  # its task type (unit.json tasks:types)
STORE = "requests"
QUEUE = "v2"  # background requests: older dispatchers read only top-level *.json and never see them
BUDGETED = "v3"  # requests with a budget or a listing: dispatchers before them read v2 and never see them
QUEUES = (BUDGETED, QUEUE)
API = 5  # the queue this dispatcher reads: v3 since unit api 5 (serve.json's api)
KEYS = "keys"  # keys/DIGEST.json: {key, id} of the request made with the idempotency key
LAST = "last.json"  # {id}: the last number given; never given again
INDEX = "index.json"  # the dispatcher's {seen, live, swept}
FINISHED = "finished.log"  # the retention's candidates: a line `N ENDED` each (key `finished`)
RETENTION = 7 * 24 * 3600.0  # the setting retention's default: seconds a finished request is kept after its end
PRUNE = 600  # seconds between two retention passes
HOLD_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$")
TASK_HOLD = "task:"  # a hold task:ID lasts while that task is not finished
TASK_MAX = 2 ** 63 - 1  # the highest task number (the tasks store's integer)
TASK_OVER = ("done", "dropped", "closed")  # the statuses of a finished task
DISPATCHER = "serve.json"  # {pid, api, beat}: the live serve stamps it every round
SEEN = 300  # seconds: a serve.json stamped longer ago names no live dispatcher
AUTO = "auto"  # budget: sized by the run from its tests (tests run --budget auto)
OLD = (f"no ARC dispatcher of api 5 seen for {SEEN}s (an older one never starts a v3 request): restart the runners "
       "with this arc")
KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
LEGACY = "queued for the newer ARC dispatcher: an older one cannot run it"
LOST = 60  # seconds a started run may take to begin
TRIES = 3
POLL = 5
TAIL = 3000
BAD = re.compile(r"^(failed|too-slow|timeout|missing): (\S*:\S+)", re.M)
NOT_ENV = "ECHO_TESTS_NOT"
SERVE = "serve"  # one dispatcher (serve or a manual tick) holds it
FIRST = "a foreground request goes first"
Outcome = Literal["started", "foreground", "no-slot", "gone"]
FIELDS = ("an arc task needs the fields tests (a list of ids), commit and callback (a command [unit, command, "
          "args...])")


class ArcError(echo_api.EchoError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- requests ---

def store(api):
    return api.store(STORE)


def queue_of(req: dict) -> str | None:
    """Where the request lives: v3 with a budget or a listing, v2 a background one, else top-level (None)."""
    if req.get("budget") is not None or req.get("list"):
        return BUDGETED
    return QUEUE if is_background(req) else None


def load(api, n: int) -> dict | None:
    root = store(api).path
    for q in QUEUES:
        try:
            return json.loads((root / q / f"{n}.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            pass
    p = root / f"{n}.json"
    try:
        req = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return None if req.get("queue") in QUEUES else req


def save(api, req: dict) -> None:
    q = queue_of(req)
    rel = f"{q}/{req['id']}.json" if q else f"{req['id']}.json"
    store(api).write(rel, json.dumps(req, indent=1, ensure_ascii=False))


def reserve(api, req: dict) -> None:
    """The top-level record a v2 or v3 request leaves for older dispatchers: done, so they do not start it, and
    numbered, so their allocation counts its id. New dispatchers read the v2 or v3 record."""
    marker = {**req, "queue": queue_of(req), "state": "done", "slot": None, "path": None, "started": None,
              "ended": None, "results": {}, "error": LEGACY, "waits": None, "log": None}
    store(api).write(f"{req['id']}.json", json.dumps(marker, indent=1, ensure_ascii=False))


@contextlib.contextmanager
def changing(api, n: int):
    """The request read and written back under its key: serve and its runs never lose each other's change."""
    with store(api).lock(key=f"req-{n}"):
        req = load(api, n)
        yield req
        if req is not None:
            save(api, req)


def numbers(api) -> list[int]:
    """Every request kept: the whole history (`arc list`, and the index or last.json built once); a round reads the
    index."""
    root = store(api).path
    out = {int(p.stem) for p in root.glob("*.json") if p.stem.isdigit()}
    for q in QUEUES:
        if (root / q).is_dir():
            out |= {int(p.stem) for p in (root / q).glob("*.json") if p.stem.isdigit()}
    return sorted(out)


def given(api) -> int | None:
    """last.json's number; None when there is none (or it is unreadable)."""
    try:
        return int(json.loads((store(api).path / LAST).read_text(encoding="utf-8"))["id"])
    except (OSError, ValueError, TypeError, KeyError):
        return None


def last_id(api) -> int:
    """The last number given (the caller holds the enqueue lock): last.json's, then the consecutive top-level N.json
    above it an older ARC copy left without writing it; the history only when there is no last.json."""
    root = store(api).path
    n = given(api)
    if n is None:
        n = max(numbers(api), default=0)
    while (root / f"{n + 1}.json").exists():
        n += 1
    return n


def pin_last(api, strict: bool = True) -> int:
    """The last number given (the caller holds the enqueue lock), written to last.json when that says another (none,
    or below a number an older copy gave): such a number is never given again once its request is gone, and the next
    last_id scans no history. A write that fails raises (OSError); not STRICT, it is said and the number returned (the
    next round writes it)."""
    n = last_id(api)
    if given(api) != n:
        try:
            store(api).write(LAST, json.dumps({"id": n}))
        except OSError as e:
            if strict:
                raise
            print(f"arc: {LAST} not written ({n}): {e}", flush=True)
    return n


def key_file(key: str) -> str:
    """The key's index entry: its sha256, so keys differing only in case (or in what a file system folds) never
    share a file."""
    return f"{KEYS}/{hashlib.sha256(key.encode('utf-8')).hexdigest()}.json"


def keyed(api, key: str) -> dict | None:
    """The request made with the idempotency key KEY (the caller holds the enqueue lock); None when there is none
    (an entry for another key, or whose request is gone or carries another key, is none)."""
    try:
        entry = json.loads((store(api).path / key_file(key)).read_text(encoding="utf-8"))
        n = int(entry["id"]) if entry.get("key") == key else None
    except (FileNotFoundError, ValueError, TypeError, KeyError, AttributeError):
        return None
    req = load(api, n) if n is not None else None
    return req if req is not None and req.get("key") == key else None


def by_key(api, key: str) -> dict | None:
    """The request made with KEY, None when there is none; never makes one."""
    with store(api).lock():
        return keyed(api, key)


def checked_budget(budget):
    """BUDGET as stored: None, AUTO, or a finite float over 0; anything else is an ArcError."""
    if budget is None or budget == AUTO:
        return budget
    if isinstance(budget, bool) or not isinstance(budget, (int, float)) or not math.isfinite(budget) \
            or not budget > 0:
        raise ArcError(f"a budget is a finite number of seconds over 0 or {AUTO}, not {budget!r}")
    return float(budget)


def task_of(name: str) -> int | None:
    """The task a hold task:ID names; None for a hold of another kind or an ID no task can have."""
    if not name.startswith(TASK_HOLD):
        return None
    tid = name[len(TASK_HOLD):]
    return int(tid) if tid.isdigit() and 1 <= int(tid) <= TASK_MAX else None


def checked_hold(name) -> str:
    if not (isinstance(name, str) and HOLD_RE.match(name)):
        raise ArcError(f"a hold is letters, digits, . _ : - (at most 200, starting with a letter or digit), "
                       f"not {name!r}")
    if name.startswith(TASK_HOLD) and task_of(name) is None:
        raise ArcError(f"a task's hold is task:ID, ID a task number from 1 to {TASK_MAX}, not {name!r}")
    return name


def holds_of(req: dict) -> dict:
    """REQ's holds {NAME: released (None: it waits)}; a record of no holds has none."""
    holds = req.get("holds")
    return holds if isinstance(holds, dict) else {}


def held(req: dict, name: str) -> bool:
    """REQ (its record, being saved) held by NAME (again, if it had let go); True when that changed it."""
    holds = holds_of(req)
    if name in holds and holds[name] is None:
        return False
    req["holds"] = {**holds, name: None}
    return True


def removable(req: dict) -> bool:
    """The retention may remove REQ once its holds let go: a caller declared one, and none got its number without."""
    return bool(holds_of(req)) and not req.get("kept")


def finished(req: dict) -> bool:
    """No dispatcher has to act on REQ again: done, no slot left to give back."""
    return req.get("state") == "done" and not req.get("cleanup")


def note_finished(api, req: dict) -> None:
    """A finished request the retention may remove is its candidate: a line `N ENDED [KEY]` in finished.log (a line
    twice is one). OSError when the line could not be appended: the caller appends it again later."""
    if finished(req) and removable(req):
        key = req.get("key")
        line = f"{req['id']} {req.get('ended') or now()}" + (f" {key}" if isinstance(key, str) and KEY_RE.match(key)
                                                               else "")
        with store(api).lock(key="finished"):
            store(api).append(FINISHED, line)


def noted(api, req: dict) -> None:
    """note_finished for a caller's hold: a line that could not be appended is the hold's ArcError (the hold is
    saved; holding again appends it)."""
    try:
        note_finished(api, req)
    except OSError as e:
        raise ArcError(f"request {req['id']} is held, but {FINISHED} did not take it ({e}): hold it again") from None


def hold(api, n: int, name: str) -> dict:
    """Request N held by NAME: the retention keeps it until NAME lets go (`release`; a task's, task:ID, once that
    task is finished); the request. No such request (never made, or gone): an ArcError. A finished one is noted for
    the retention on every hold, a new one or not, so a hold given again after a failed note notes it."""
    checked_hold(name)
    with changing(api, n) as req:
        if req is None:
            raise ArcError("no such request")
        held(req, name)
    noted(api, req)
    return req


def release(api, n: int, name: str) -> bool:
    """NAME no longer waits for request N (the time it let go is kept: the request had a waiter, and has none now):
    True when it was waiting. A request that is gone holds nothing: False."""
    checked_hold(name)
    with changing(api, n) as req:
        if req is None or name not in holds_of(req) or holds_of(req)[name] is not None:
            return False
        req["holds"] = {**holds_of(req), name: now()}
    return True


def request(api, commit: str, tests: list[str], explicit: bool = False, background: bool = False,
            budget: float | str | None = None, key: str | None = None, listing: bool = False,
            hold: str | None = None) -> int:
    """Queues a run of `tests` at `commit` on this set; its number. explicit: a fresh run, outcomes from its report
    (needs the tests unit api 3). background: it yields to every other request (serve starts it only when no
    foreground one is queued) and its run borrows no parallel slots. budget: an explicit run's wall seconds (None:
    the setting explicit_budget; AUTO: sized by the run from its tests, tests unit api 4). listing: no tests, the
    run lists the commit's tests (tests unit api 4). key: the caller's idempotency key: the request made with it is
    returned (the same commit, tests, mode and budget, else a conflict), never a second one. hold: who waits for its
    result (the retention keeps it until NAME lets go; a task's, task:ID, until that task is finished), on a request
    returned by its key too; a request made with no hold, or returned by its key to an ask with none, is kept for
    good (`kept`): that caller may read it whenever."""
    tests = list(dict.fromkeys(t for t in tests if t))
    if listing and (tests or explicit or budget is not None):
        raise ArcError("a listing request (--list) takes no tests, --explicit or --budget")
    if not tests and not listing:
        raise ArcError("a request needs at least one test id")
    if key is not None and not (isinstance(key, str) and KEY_RE.match(key)):
        raise ArcError(f"a request key is letters, digits, . _ - (at most 120, starting with a letter or digit), "
                       f"not {key!r}")
    if hold is not None:
        checked_hold(hold)
    if budget is not None and not explicit:
        raise ArcError("a budget is an explicit request's (--explicit): an ordinary run has none")
    budget = checked_budget(budget)
    tests_api = api.of("tests").unit.contract
    if explicit and tests_api < 3:
        raise ArcError("an explicit request needs the tests unit api 3 (fresh runs with explicit per-test reports)")
    if (listing or budget == AUTO) and tests_api < 4:
        raise ArcError("a listing request or the budget auto needs the tests unit api 4")
    sha = api.git("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}", check=False)
    if not sha:
        raise ArcError(f"no such commit: {commit}")
    wanted = {"commit": sha, "tests": tests, "list": bool(listing), "background": bool(background),
              "explicit": bool(explicit), "budget": budget}
    with store(api).lock():
        if key is not None:
            had = keyed(api, key)
            if had is not None:
                differs = [k for k, v in wanted.items() if had.get(k, False if k == "list" else None) != v]
                if differs:
                    raise ArcError(f"the key {key} is request {had['id']}, with another {', '.join(differs)}")
                if hold is not None or not had.get("kept"):  # a removal takes this lock first: it is still there
                    with changing(api, had["id"]) as cur:
                        if cur is not None and hold is not None:
                            held(cur, hold)
                        elif cur is not None:
                            cur["kept"] = True  # this caller got it without a hold: kept for good
                    if cur is not None and hold is not None:
                        noted(api, cur)
                return had["id"]
        n = last_id(api) + 1
        req = {"id": n, "key": key, **wanted, "build": str(api.set.path), "tests_api": tests_api, "state": "queued",
               "made": now(), "tries": 0, "slot": None, "path": None, "reservation": None, "cleanup": None,
               "started": None, "ended": None, "results": {}, "error": None, "waits": None, "log": None,
               "holds": {hold: None} if hold is not None else {}, "kept": hold is None}
        if key is not None:
            # first: a stop before the request leaves a key to nothing, which the next ask overwrites
            store(api).write(key_file(key), json.dumps({"key": key, "id": n}))
        if queue_of(req):
            reserve(api, req)
        save(api, req)
        store(api).write(LAST, json.dumps({"id": n}))  # last: a stop before it leaves N.json, which last_id finds
    return n


def is_background(req: dict) -> bool:
    """A request without the key (made before it) is a foreground one."""
    return bool(req.get("background"))


def new_foreground(api, after: int) -> bool:
    """A foreground request queued after request number AFTER (the last one in a dispatcher's snapshot). Allocation
    is consecutive under the store's lock and leaves a top-level file for every number, so only the successive
    numbers above AFTER need checking (a v3 one, budgeted, may be a foreground request)."""
    root = store(api).path
    n = after + 1
    while (root / f"{n}.json").exists():
        req = load(api, n)
        if req is not None and req.get("state") == "queued" and not is_background(req):
            return True
        n += 1
    return False


def summary(req: dict) -> str:
    if req.get("error"):
        return f"ARC request {req['id']} at {req['commit'][:10]}: {req['error']}"
    if req.get("list"):
        return f"ARC request {req['id']} at {req['commit'][:10]}: {req.get('listed') or 0} tests listed"
    bad = sorted(t for t, r in req["results"].items() if r != "passed")
    return (f"ARC request {req['id']} at {req['commit'][:10]}: {len(req['results']) - len(bad)} passed, {len(bad)} "
            f"failed" + (f" ({', '.join(bad)})" if bad else ""))


# --- slots ---

def borrow(api, n: int, commit: str) -> Path:
    return borrow_reserved(api, n, commit)[0]


def borrow_reserved(api, n: int, commit: str, reservation: str | None = None) -> tuple[Path, str]:
    with contextlib.redirect_stdout(io.StringIO()):
        return slots_.borrow_reserved(slots_.Slots(api), f"arc-{n}", commit, TAG, reservation=reservation)


def held_by(api, reservation: str) -> list[int]:
    """The ARC slots whose holder is RESERVATION; an unreadable holder proves nothing and is left out."""
    slots = slots_.Slots(api)
    out = []
    for slot in slots.tag_slots.get(TAG, []):
        try:
            info = slots.slot(slot).read()
        except (echo_api.EchoError, OSError):
            continue
        if info is not None and info.get("id") == reservation:
            out.append(slot)
    return out


def claim_id(api, req: dict) -> str | Outcome:
    """The reservation id REQ's borrow takes, saved on the request before it borrows. A saved one (an earlier claim
    was stopped, or found no slot) is kept once no ARC slot holds it any more: a slot still holding it is given back
    first, and 'no-slot' while that fails. 'gone': the request is not queued any more."""
    saved = req.get("claiming")
    if saved:
        for slot in held_by(api, saved):
            if not release_owned(api, slot, saved):
                set_wait(api, req, f"slot {slot} of an interrupted borrow not given back yet")
                return "no-slot"
        return saved
    fresh = uuid.uuid4().hex
    with changing(api, req["id"]) as cur:
        if cur is None or cur["state"] != "queued":
            return "gone"
        cur["claiming"] = fresh
    req["claiming"] = fresh
    return fresh


def free(api, slot: int | None, expected: str | None = None) -> None:
    if slot is None:
        return
    with contextlib.redirect_stdout(io.StringIO()):
        slots_.release(slots_.Slots(api), int(slot), force=True, expected=expected)


def release_owned(api, slot: int, expected: str | None) -> bool:
    """Release slot only while it still holds reservation EXPECTED. True: it no longer holds it (released, free, or
    another reservation's); False: ownership is missing/unreadable or release failed, so retry later without forcing."""
    if not expected:
        return True  # nothing was recorded to prove ownership of: leave the slot alone
    try:
        slots = slots_.Slots(api)
        info = slots.slot(slot).read()
    except (echo_api.EchoError, OSError):
        return False  # unreadable: never release what cannot be verified
    if info is None or info.get("id") != expected:
        return True  # already free, or another holder now: never touch it
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            slots_.release(slots, slot, force=True, expected=expected)
    except (echo_api.EchoError, OSError) as e:
        print(f"arc: slot {slot} not given back: {e}")
        return False
    return True


# --- serve ---

def running(api, n: int) -> bool:
    """A run holds the key run-N."""
    try:
        with store(api).lock(key=f"run-{n}", wait=0):
            return False
    except echo_api.Busy:
        return True


def age(stamp: str | None) -> float:
    return (datetime.now(timezone.utc) - datetime.fromisoformat(stamp)).total_seconds() if stamp else 0.0


def lost(api, n: int) -> None:
    slot = reservation = None
    with changing(api, n) as req:
        if req is None:
            return
        gone = (req["state"] == "running" and not running(api, n)
                or req["state"] == "starting" and age(req["started"]) > LOST and not running(api, n))
        if not gone:
            return
        slot, reservation = req["slot"], req.get("reservation")
        req["tries"] += 1
        req.update(slot=None, path=None, reservation=None, started=None)
        if req["tries"] >= TRIES:
            req.update(state="done", ended=now(), error=f"the run was lost {req['tries']} times")
        else:
            req["state"] = "queued"
    if slot is not None and not release_owned(api, slot, reservation):
        note_cleanup(api, n, slot, reservation)


def start_run(api, n: int) -> None:
    warning = api.detach(api.command("arc", "exec", [str(n)]), log=store(api).path / f"{n}.exec.log")
    if warning:
        print(f"arc: request {n}: {warning}")


def set_wait(api, req: dict, why: str | None) -> None:
    """Set the known snapshot request REQ's wait message when it differs."""
    if req.get("waits") == why:
        return
    with changing(api, req["id"]) as cur:
        if cur is not None and cur.get("waits") != why:
            cur["waits"] = why
    req["waits"] = why


def clear_cleanup(api, req: dict) -> bool:
    """Retry releasing the slot REQ still had to give back. True: nothing pending (released, no longer ours, or free)
    and the cleanup field is cleared; False: ownership is unreadable or release failed, retry before borrowing."""
    cleanup = req.get("cleanup")
    if not cleanup:
        return True
    if not release_owned(api, cleanup["slot"], cleanup.get("reservation")):
        return False
    with changing(api, req["id"]) as cur:
        if cur is not None:
            cur["cleanup"] = None
    req["cleanup"] = None
    return True


def note_cleanup(api, n: int, slot: int, reservation: str | None) -> None:
    """Remember that request N still has to give back SLOT (reservation id RESERVATION) when ownership could not be
    verified or release failed."""
    try:
        with changing(api, n) as req:
            if req is not None:
                req["cleanup"] = {"slot": slot, "reservation": reservation}
    except (echo_api.EchoError, OSError) as e:
        print(f"arc: request {n}: cleanup of slot {slot} not saved: {e}")


def hold_background(api, queue: list[dict]) -> None:
    """The queued background requests of the snapshot wait for a queued foreground one."""
    for req in queue:
        set_wait(api, req, FIRST)


def clear_first(api, queue: list[dict]) -> None:
    """No foreground request is queued: background ones of the snapshot that still say one goes first do not."""
    for req in queue:
        if req.get("waits") == FIRST:
            set_wait(api, req, None)


def persisted(api, n: int, slot: int, path: Path, reservation: str, guard=None) -> Outcome:
    """Mark request N as starting on PATH with its reservation id; 'started', 'foreground' when GUARD (a
    no-new-foreground check) fails, or 'gone' when it is not queued any more. GUARD runs under the store's enqueue
    lock with the update, so a request queued meanwhile is either seen or waits for the transition."""
    def attempt() -> Outcome:
        if guard is not None and not guard():
            return "foreground"
        with changing(api, n) as cur:
            if cur is None or cur["state"] != "queued":
                return "gone"
            cur.update(state="starting", slot=slot, path=str(path), reservation=reservation, claiming=None,
                       cleanup=None, started=now(), waits=None)
            return "started"
    if guard is None:
        return attempt()
    with store(api).lock():
        return attempt()


def claim(api, req: dict, guard=None) -> Outcome:
    """Borrow a slot for request REQ and persist it starting, launching its run: 'started'; 'foreground' when GUARD
    refuses before or after the borrow (the slot is given back); 'no-slot' when borrowing failed or a pending slot
    cleanup could not be verified (the request waits); 'gone' when it is no longer queued. The borrow's id is saved
    on the request first (claim_id), so a stop between the borrow and saving the request starting is undone by its
    next claim. A reservation whose starting state was not saved is freed only if it still holds the id this borrow
    got; a cleanup that cannot be verified is kept on the request for a later retry before another borrow."""
    n = req["id"]
    if req.get("cleanup") and not clear_cleanup(api, req):
        set_wait(api, req, f"slot {req['cleanup']['slot']} not given back yet")
        return "no-slot"
    if guard is not None and not guard():
        return "foreground"
    ident = claim_id(api, req)
    if ident in ("no-slot", "gone"):
        return ident
    try:
        path, reservation = borrow_reserved(api, n, req["commit"], ident)
    except echo_api.EchoError as e:
        if guard is not None and not guard():
            return "foreground"
        set_wait(api, req, str(e))
        return "no-slot"
    slot = int(path.name)
    kept = False
    try:
        outcome = persisted(api, n, slot, path, reservation, guard)
        kept = outcome == "started"
    finally:
        if not kept and not release_owned(api, slot, reservation):
            note_cleanup(api, n, slot, reservation)
    if kept:
        start_run(api, n)
    return outcome


def start_foreground(api, queue: list[dict]) -> bool:
    """The foreground requests of the snapshot, in order, onto free ARC slots. False when the oldest of them got
    none (it waits and says why): the ones behind it do not pass it."""
    for req in queue:
        if claim(api, req) != "started":
            return False
    return True


def start_background(api, req: dict, last: int) -> Outcome:
    """One queued background request of the snapshot: 'started'; 'no-slot' when no slot was free or cleanup is
    pending; 'foreground' when a foreground request was queued after the snapshot's LAST id; 'gone' when it is no
    longer queued."""
    return claim(api, req, lambda: not new_foreground(api, last))


class Index:
    """The dispatcher's index.json (the module's doc): only the holder of `serve` reads it to dispatch and writes it.
    It holds what a round needs, never the finished history: a round's cost is its live requests."""

    def __init__(self, seen: int = 0, live=(), swept: str | None = None):
        self.seen, self.live, self.swept = seen, set(live), swept
        self.saved = None  # the text on disk: a round that changed nothing writes nothing

    @classmethod
    def of(cls, api) -> "Index":
        """The saved index; none (a new store, an upgrade) or an unreadable one: built from the history, once (its
        held finished requests noted in finished.log again: a line twice is one)."""
        try:
            text = (store(api).path / INDEX).read_text(encoding="utf-8")
            d = json.loads(text)
            idx = cls(int(d["seen"]), (int(n) for n in d["live"]), d.get("swept"))
            idx.saved = text
            return idx
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
        with store(api).lock():
            seen = pin_last(api, strict=False)
        idx = cls(seen)
        for n in numbers(api):
            if n <= seen:
                idx.take(api, n, load(api, n))
        return idx

    def write(self, api) -> None:
        text = json.dumps({"seen": self.seen, "live": sorted(self.live), "swept": self.swept})
        if text != self.saved:
            store(api).write(INDEX, text)
            self.saved = text

    def take(self, api, n: int, req: dict | None) -> dict | None:
        """Request N as just read (REQ), live in the index or new to it, sorted in: live while a dispatcher may still
        have to act on it (not finished); finished, noted for the retention (note_finished) and out of the index, but
        a note that fails keeps it live (said), so the next round notes it again; gone, out. REQ."""
        if req is not None and not finished(req):
            self.live.add(n)
            return req
        if req is not None:
            try:
                note_finished(api, req)
            except OSError as e:
                print(f"arc: request {n} finished, not noted in {FINISHED} yet: {e}", flush=True)
                self.live.add(n)
                return req
        self.live.discard(n)
        return req


def round_(api) -> None:
    """One dispatch round (the caller holds `serve`), over the index's live requests only: pending slot cleanups
    retried and lost runs back in the queue; one snapshot of the queued records (the numbers given since the index's
    `seen` taken in under the enqueue lock, the high-water mark); then the foreground requests in order; then the
    background ones, in order, each only while no foreground request is queued (checked among the consecutive ids
    allocated after the snapshot). last.json is written again when it says another number than the last given (so no
    later round scans the history). A request seen finished goes to the retention's candidates when it may be removed
    (one whose note failed stays live and is noted again). The index is saved
    before the dispatch; then the retention's pass, when due (its failure is said, never the round's)."""
    idx = Index.of(api)
    for n in sorted(idx.live):
        req = load(api, n)
        if req is None:
            continue
        if req.get("cleanup"):
            clear_cleanup(api, req)
        if req["state"] in ("starting", "running"):
            lost(api, n)
    with store(api).lock():
        last = pin_last(api, strict=False)
    idx.live.update(range(idx.seen + 1, last + 1))
    idx.seen = max(idx.seen, last)
    snapshot = []
    for n in sorted(idx.live):
        req = idx.take(api, n, load(api, n))
        if req is not None and req["state"] == "queued":
            snapshot.append(req)
    idx.write(api)
    dispatch(api, snapshot, last)
    if due(api, idx):
        idx.swept = now()
        try:
            prune(api, idx)
        except Exception as e:  # noqa: BLE001: the retention never stops the dispatch; the next pass tries again
            print(f"arc: the retention's pass failed: {type(e).__name__}: {e}", flush=True)
        idx.write(api)


def dispatch(api, snapshot: list[dict], last: int) -> None:
    """The queued requests of the snapshot (LAST its high-water mark) onto free ARC slots: the foreground ones in
    order, then the background ones while no foreground one is queued."""
    foreground = [r for r in snapshot if not is_background(r)]
    background = [r for r in snapshot if is_background(r)]
    if not start_foreground(api, foreground):
        hold_background(api, background)
        return
    if new_foreground(api, last):
        hold_background(api, background)
        return
    clear_first(api, background)
    for i, req in enumerate(background):
        outcome = start_background(api, req, last)
        if outcome == "started":
            continue
        if outcome == "foreground":
            hold_background(api, background[i:])
        return


# --- retention ---

def retention(api) -> float | None:
    """The setting retention: seconds a finished request is kept after its end; None: kept for good (0)."""
    keep = float(api.settings.get("retention", RETENTION))
    return keep if keep > 0 else None


def due(api, idx: Index) -> bool:
    """The retention's pass is due: the setting is on and the last pass is PRUNE seconds ago (or none)."""
    return retention(api) is not None and not (idx.swept and since(idx.swept) < PRUNE)


def since(stamp: str | None) -> float:
    """Seconds since STAMP; 0 for none or one that is no time (kept, never taken as old)."""
    try:
        return age(stamp)
    except (TypeError, ValueError):
        return 0.0


class Holds:
    """Who still waits for a finished request: its holds not let go, a task's (task:ID) only while that task is not
    finished. The tasks are read once per pass, on the first task hold; a task store that cannot be read keeps every
    task's hold. A task:ID no task can have (stored by hand or before the check) names no task."""

    def __init__(self, api):
        self.api, self.tasks, self.status = api, None, {}

    def waiting(self, req: dict) -> list[str]:
        return [h for h, released in holds_of(req).items() if released is None and self.waits(h)]

    def waits(self, name: str) -> bool:
        if not name.startswith(TASK_HOLD):
            return True  # a caller's own hold: until it lets go
        tid = task_of(name)
        if tid is None:
            return False
        if tid not in self.status:
            self.status[tid] = self.task_status(tid)
        status = self.status[tid]
        return status is not None and status not in TASK_OVER

    def task_status(self, tid: int) -> str | None:
        """The task's status; None when there is no such task (or no task at all); '?' when unreadable."""
        try:
            if self.tasks is None:
                self.tasks = Tasks(self.api, readonly=True, scoped=False)
            return self.tasks.status_of(tid) if self.tasks.exists else None
        except (echo_api.EchoError, TaskError, sqlite3.Error, OSError, OverflowError, ValueError):
            return "?"

    def close(self) -> None:
        if self.tasks is not None:
            self.tasks.close()


def finished_lines(text: str) -> dict[int, tuple[str, str | None]]:
    """finished.log's candidates {N: (ended, key)}; a line that is no `N ENDED [KEY]` is left out, a number twice is
    one (a key any of its lines names is kept)."""
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) in (2, 3) and parts[0].isdigit():
            key = parts[2] if len(parts) == 3 and KEY_RE.match(parts[2]) else None
            ended, had = out.get(int(parts[0]), (parts[1], None))
            out[int(parts[0])] = (ended, had or key)
    return out


def finished_line(n: int, ended: str, key: str | None) -> str:
    return f"{n} {ended}" + (f" {key}" if key else "") + "\n"


def prune(api, idx: Index) -> None:
    """The retention's pass (the caller saw it due): last.json first raised to the last number given, so a gap a
    removal leaves is never given again; then every candidate of finished.log that ended longer than the setting
    retention ago goes (remove), but the newest request. finished.log is then rewritten under its key with the lines
    kept (held, too young, the newest, busy) and the ones appended during the pass."""
    keep = retention(api)
    with store(api).lock():
        top = pin_last(api)
    path = store(api).path / FINISHED
    with store(api).lock(key="finished"):
        try:
            seen = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
    kept = finished_lines(seen)  # a line goes only once its request is settled: a pass stopped midway loses none
    holds = Holds(api)
    try:
        for n, (ended, key) in sorted(kept.items()):
            if n >= top or since(ended) <= keep:
                continue
            outcome = remove(api, n, holds, key)
            if outcome in ("gone", "kept", "live"):
                del kept[n]
            if outcome == "live":
                idx.live.add(n)  # its next finish notes it again
    finally:
        holds.close()
        with store(api).lock(key="finished"):
            text = path.read_text(encoding="utf-8") if path.exists() else ""
            later = text[len(seen):] if text.startswith(seen) else text
            store(api).write(FINISHED, "".join(finished_line(n, *v) for n, v in sorted(kept.items())) + later)


def remove(api, n: int, holds: Holds, key: str | None = None) -> str:
    """Request N with all its files, under the enqueue lock (an ask with its key never gets a number this removes)
    and its key (a change to it is never lost or brought back): 'gone'; 'held' while someone waits for it, 'kept' when
    the retention may not remove it (no hold declared, or a caller got it without one: kept for good), 'live' when it
    is not finished after all, 'busy' when a file could not go yet (held open: tried again at the next pass). Its log,
    exec log and rows go first: one that cannot go leaves the request whole, readable by number and by key. Then its
    records, the top-level N.json last of them, then the key's entry (only while it names N): a stop midway leaves a
    remnant the next pass finishes, the key known from the candidate's line (KEY) once no record says it."""
    root, st = store(api).path, store(api)
    with st.lock(), st.lock(key=f"req-{n}"):
        req = load(api, n)
        if req is not None:
            if not finished(req):
                return "live"
            if not removable(req):
                return "kept"
            if holds.waiting(req):
                return "held"
        try:
            top = json.loads((root / f"{n}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            top = None
        said = (req or (top if isinstance(top, dict) else None) or {}).get("key") or key
        try:
            for p in (root / f"{n}.log", root / f"{n}.exec.log", rows_file(api, n),
                      *(root / q / f"{n}.json" for q in QUEUES), root / f"{n}.json"):
                p.unlink(missing_ok=True)
            if isinstance(said, str) and KEY_RE.match(said):
                entry = root / key_file(said)
                try:
                    named = json.loads(entry.read_text(encoding="utf-8")).get("id") == n
                except (OSError, ValueError, AttributeError):
                    named = False
                if named:
                    entry.unlink(missing_ok=True)
        except OSError as e:
            print(f"arc: request {n} not removed yet: {e}", flush=True)
            return "busy"
    for lock in (f"req-{n}", f"run-{n}"):  # after its key is let go; one held open again stays
        with contextlib.suppress(OSError):
            (st.locks_dir / f"{lock}.lock").unlink(missing_ok=True)
    return "gone"


def tick(api) -> None:
    """One round of serve, refused while another dispatcher holds `serve`."""
    try:
        with store(api).lock(key=SERVE, wait=0):
            round_(api)
    except echo_api.Busy:
        raise ArcError("another arc serve or tick runs") from None


def serve(api) -> int:
    try:
        with store(api).lock(key=SERVE, wait=0):
            print(f"arc serve: pid {os.getpid()}", flush=True)
            try:
                while True:
                    try:
                        store(api).write(DISPATCHER, json.dumps({"pid": os.getpid(), "api": API, "beat": now()}))
                        round_(api)
                    except echo_api.EchoError as e:
                        print(f"arc serve: {e}", flush=True)
                    time.sleep(POLL)
            finally:
                with contextlib.suppress(OSError):
                    (store(api).path / DISPATCHER).unlink()
    except echo_api.Busy:
        print("arc serve: another one runs", flush=True)
        return 1


def dispatcher_alive(api) -> bool:
    """A serve of this api (or a later one) runs: it stamped serve.json less than SEEN seconds ago. An older serve
    writes none."""
    try:
        rec = json.loads((store(api).path / DISPATCHER).read_text(encoding="utf-8"))
        level, beat = int(rec["api"]), datetime.fromisoformat(rec["beat"])
    except (OSError, ValueError, TypeError, KeyError):
        return False
    return level >= API and (datetime.now(timezone.utc) - beat).total_seconds() < SEEN


def shown(api, req: dict) -> dict:
    """REQ as `show` and `list` print it: a queued v3 request no dispatcher of this api serves says why it waits,
    over any wait it saved (that one was said by a dispatcher that serves no longer)."""
    if req.get("state") == "queued" and queue_of(req) == BUDGETED and not dispatcher_alive(api):
        return {**req, "waits": OLD}
    return req


# --- a run ---

def results_of(tests: list[str], code: int, out: str) -> dict:
    """{ID: result} from the run's output: the tests named on a RESULT: ID line have that result, the rest passed;
    a failed run that names none of them raises ArcError."""
    bad = {tid: res for res, tid in BAD.findall(out) if tid in tests}
    if code != 0 and not bad:
        raise ArcError(f"the tests run failed naming none of the tests (exit {code}): {out[-TAIL:].strip()}")
    return {t: bad.get(t, "passed") for t in tests}


OUTCOMES = ("passed", "failed", "too-slow", "timeout", "skipped")
EXPECTED_EXITS = (0, 1, 3)  # tests run: 0 green, 1 some failed or not run, 3 the bounded budget was spent
EXPLICIT_REPORT = 1  # the completed report version an explicit executor stamps on the request
EXPLICIT_BUDGET = 300.0  # default wall seconds a fresh explicit run gets (setting explicit_budget)


def explicit_results(tests: list[str], code: int, out: str, report: Path) -> dict:
    """{ID: result} from the run's JSON report: each requested test's own result. `missing` only for a discovery miss
    (`listed: false`); a listed test the adapter omitted is `incomplete`, a timeout whose adapter never started is
    `incomplete` (work never started), an unknown value `unknown`. Exit 3 (budget) is accepted only with a report
    carrying a timeout; an unexpected exit code or no report is ArcError (an unsuccessful run is never a verdict)."""
    if code not in EXPECTED_EXITS:
        raise ArcError(f"the tests run exited {code}, not 0, 1 or 3: {out[-TAIL:].strip()}")
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        raise ArcError(f"the tests run wrote no report (exit {code}): {out[-TAIL:].strip()}")
    out_map = {}
    for t in tests:
        r = data.get(t)
        res = r.get("result") if isinstance(r, dict) else None
        if res == "timeout":
            out_map[t] = "incomplete" if isinstance(r, dict) and r.get("started") is False else "timeout"
        elif res in OUTCOMES:
            out_map[t] = res
        elif res == "missing" and isinstance(r, dict) and r.get("listed") is False:
            out_map[t] = "missing"
        elif res == "missing":
            out_map[t] = "incomplete"  # listed, but the adapter did not report it
        else:
            out_map[t] = "unknown"
    if code == 3 and "timeout" not in out_map.values():
        raise ArcError(f"the tests run exited 3 (over budget) without a timeout result: {out[-TAIL:].strip()}")
    return out_map


def rows_file(api, n: int) -> Path:
    return store(api).path / f"{n}.rows.json"


def list_rows(api, req: dict, n: int, env: dict, log: Path) -> int:
    """A listing request's run: `tests list --json` in its slot, the rows kept in N.rows.json; their count."""
    r = api.run("tests", "list", ["--json"], build=req["build"], root=req["path"], env=env, capture_output=True,
                text=True, encoding="utf-8", errors="replace")
    log.write_text(r.stderr, encoding="utf-8")
    try:
        if r.returncode:
            raise ValueError
        rows = json.loads(r.stdout)
        if not isinstance(rows, list):
            raise ValueError
    except ValueError:
        raise ArcError(f"`tests list --json` failed (exit {r.returncode}): {(r.stdout + r.stderr)[-TAIL:].strip()}") \
            from None
    store(api).write(rows_file(api, n).name, json.dumps(rows, ensure_ascii=False))
    return len(rows)


def finished_listing(api, n: int) -> dict:
    req = load(api, n)
    if req is None:
        raise ArcError("no such request")
    if not req.get("list") or req["state"] != "done" or req.get("error") or req.get("listed") is None:
        raise ArcError(f"request {n} is no finished listing")
    return req


def rows(api, n: int) -> list:
    """The rows a finished listing request N kept; refused once its caller dropped them."""
    req = finished_listing(api, n)
    if req.get("dropped"):
        raise ArcError(f"request {n}: its rows were dropped at {req['dropped']} (its caller took them)")
    try:
        return json.loads(rows_file(api, n).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ArcError(f"request {n}: its rows are unreadable: {e}") from None


def drop_rows(api, n: int) -> None:
    """The caller of listing request N took its rows: N.rows.json is removed and the request says when (`dropped`),
    so a listing kept for each sweep does not stay on disk. Again: nothing more."""
    finished_listing(api, n)
    with changing(api, n) as req:
        if not req.get("dropped"):
            req["dropped"] = now()
    rows_file(api, n).unlink(missing_ok=True)


def run_tests(api, req: dict, n: int, env: dict, log: Path) -> dict:
    """A request's `tests run` in its slot: {ID: result}."""
    explicit = bool(req.get("explicit"))
    new_tests = int(req.get("tests_api") or 0) >= 3
    if explicit and not new_tests:
        raise ArcError("an explicit request needs a tests unit api 3 build (this request is pinned to an older one)")
    budget = req.get("budget") or api.settings.get("explicit_budget", EXPLICIT_BUDGET)
    budget = AUTO if budget == AUTO else f"{float(budget):.15g}"
    alone = ["--parallel", "0"] if is_background(req) else []  # a background run holds its one slot only
    with tempfile.TemporaryDirectory(prefix=f"arc-{n}-") as d:
        ids_file, report = Path(d) / "ids.txt", Path(d) / "report.json"
        ids_file.write_text("".join(t + "\n" for t in req["tests"]), encoding="utf-8")
        ids_args = (["--ids-file", str(ids_file)] if new_tests
                    else [a for t in req["tests"] for a in ("--id", t)])  # legacy build: the old invocation
        if explicit:
            ids_args += ["--force", "--allow-missing", "--report", str(report), "--budget", budget]
        r = api.run("tests", "run", [*alone, *ids_args], build=req["build"], root=req["path"],
                    env={**env, "ECHO_SLOT_TAG": TAG}, capture_output=True, text=True, encoding="utf-8",
                    errors="replace")
        out = r.stdout + r.stderr
        log.write_text(out, encoding="utf-8")
        return (explicit_results(req["tests"], r.returncode, out, report) if explicit
                else results_of(req["tests"], r.returncode, out))


def execute(api, n: int) -> int:
    """`arc exec N`: the request's run in its slot, holding the key run-N; the slot freed at the end, only while it
    still holds the reservation the request started with."""
    with store(api).lock(key=f"run-{n}", wait=0):
        with changing(api, n) as req:
            if req is None or req["state"] != "starting":
                return 0  # declared lost meanwhile: not this run's any more
            req["state"] = "running"
        slot, reservation = req["slot"], req.get("reservation")
        log = store(api).path / f"{n}.log"
        error, results, cleanup = None, {}, None
        explicit, listing = bool(req.get("explicit")), bool(req.get("list"))
        listed = None
        try:
            env = {k: v for k, v in api.env(req["build"]).items() if k not in (SCOPE_ENV, RUN_ENV, NOT_ENV)}
            if listing:
                listed = list_rows(api, req, n, env, log)
            else:
                results = run_tests(api, req, n, env, log)
        except echo_api.EchoError as e:
            error = str(e)
        finally:
            if slot is not None and not release_owned(api, slot, reservation):
                cleanup = {"slot": slot, "reservation": reservation}
        with changing(api, n) as req:
            if req is not None:
                req.update(state="done", ended=now(), slot=None, path=None, reservation=None,
                           cleanup=cleanup or req.get("cleanup"), results=results, error=error, log=str(log))
                if explicit and error is None:
                    req["report_version"] = EXPLICIT_REPORT  # proof the new executor ran it explicitly
                if listing and error is None:
                    req["listed"] = listed
    return 0


# --- the task type ---

def provide(api, payload) -> dict:
    """matt-flow:arc: arc is matt-flow's ARC unit, its tasks of type arc."""
    return {"type": TYPE}



def _env(api) -> dict:
    return {k: v for k, v in api.env().items() if k not in (SCOPE_ENV, RUN_ENV)}


def tasks(api, *args: str, input: str | None = None) -> str:
    r = api.run("tasks", args[0], list(args[1:]), env=_env(api), input=input, capture_output=True, text=True,
                encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise ArcError(f"tasks {' '.join(args[:2])}: {(r.stdout + r.stderr).strip()}")
    return r.stdout.strip()


def checked(fields: dict) -> tuple[list[str], str, list[str]]:
    tests, commit, cb = fields.get("tests"), fields.get("commit"), fields.get("callback")
    if not (isinstance(tests, list) and tests and all(isinstance(t, str) for t in tests) and isinstance(commit, str)
            and isinstance(cb, list) and len(cb) >= 2 and all(isinstance(a, str) for a in cb)):
        raise ArcError(FIELDS)
    return tests, commit, cb


def prepare(api, task: dict) -> dict:
    f, tid = task["fields"], str(task["id"])
    req = load(api, int(f["request"])) if str(f.get("request") or "").isdigit() else None
    if req is None or req.get("error"):
        try:
            tests, commit, _ = checked(f)
            n = request(api, commit, tests, hold=f"{TASK_HOLD}{tid}")  # kept while the task waits
        except ArcError as e:
            return {"block": str(e)}
        tasks(api, "field", tid, "request", str(n))
        req = load(api, n)
    elif holds_of(req).get(f"{TASK_HOLD}{tid}", "") is not None or finished(req):
        # one its field names made before holds is held now; a finished one is noted for the retention again (a note
        # that failed: this prepare answers wait, the next one holds it again)
        try:
            req = hold(api, req["id"], f"{TASK_HOLD}{tid}")
        except ArcError as e:
            return {"wait": str(e)}
    if req["state"] != "done":
        return {"wait": f"ARC request {req['id']} {req['state']}" + (f": {req['waits']}" if req.get("waits") else "")}
    return {"input": summary(req), "env": {"ECHO_ARC_REQUEST": str(req["id"])}}


def finish(api, task: dict) -> None:
    f, tid = task["fields"], str(task["id"])
    req = load(api, int(f["request"])) if str(f.get("request") or "").isdigit() else None
    try:
        if req is None or req["state"] != "done":
            raise ArcError(f"no finished ARC request in the field request ({f.get('request')!r})")
        if req.get("error"):
            raise ArcError(summary(req))
        _, _, cb = checked(f)
        r = api.run(cb[0], cb[1], cb[2:], env=_env(api), input=json.dumps({"task": task, "request": req},
                                                                           ensure_ascii=False),
                    capture_output=True, text=True, encoding="utf-8", errors="replace")
        out = (r.stdout + r.stderr).strip()
        if r.returncode != 0:
            raise ArcError(f"{summary(req)}; the callback {' '.join(cb[:2])} failed: {out[-TAIL:]}")
    except ArcError as e:
        tasks(api, "move", tid, "blocked", "--reason", str(e)[-500:])
        return
    tasks(api, "section", tid, "result", "-", input=summary(req) + (f"\n\n{out}" if out else ""))
    tasks(api, "move", tid, "done")
