"""ARC (auto revert check): runs given tests at a given commit on the slots tagged ARC and says, per test, whether it
passed. It knows nothing of who asks or why.

Requests: the clone's store arc:requests (every worktree sees them), N.json {id, commit, tests, build, background,
state (queued, starting, running, done), made, tries, slot, path, started, ended, results {ID: passed | failed |
too-slow | timeout | missing}, error, waits, log}; N.log the run's output. `build`: the set the requester ran on (a
chain's): the tests run on it. `background` (a request without the key is not): a sweep's tests, which yield to every
other request.

serve (a runner service, runner:services) holds the store's key `serve` while it runs: one at a time. Each round
(`tick`): a request whose run is gone is freed and queued again, TRIES times at most, then an error; then the queued
foreground ones in order go onto free slots tagged ARC (slots' `borrow` at the commit); the oldest that gets none waits
and `waits` says why (no slot tagged ARC: the slots setting `tags` gives them). A background request starts only when
no foreground one is left queued, so a foreground request that waits for a slot is never passed by one; it is then
the same, in order, among the background ones. A background run is never preempted or killed: a foreground request
waits for the slot it frees. A started run is a detached `arc exec N`:
it holds the store's key `run-N` while it runs, so a running request whose key is free lost its run; one still
starting after LOST seconds never got it. The run is `tests run --id ...` for the slot's worktree on the request's
set, with ECHO_SLOT_TAG=ARC (its parallel slots are ARC ones too; a background run takes none: `--parallel 0`, so
it never holds more than its one slot) and without ECHO_TESTS_NOT (the ids are the selection); a test it names on a `RESULT: ID` line (failed, too-slow, timeout, missing) has that result, every other
one passed; a run that fails naming none of them is the request's error. The slot is freed at the end.

Task type `arc` (agent tag arc): fields `tests` (ids), `commit`, `callback` (a command `[unit, command,
args...]`). Its prepare queues the request (field `request`; a foreground one) and answers `wait` while it is not done; bad fields or a
commit that is none answer `block`. Then a script agent runs (`arc show N`: the request into the run's log) and the
finish hands the results to the callback, JSON {task, request} on stdin: it passes, its output and the summary are the
task's result and the task is done; it fails, or the request has an error, the task is blocked (the callback is not
called then). Opened again after an error, the task queues a new request."""
import contextlib
import io
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from echo import api as echo_api
from echo_ext.slots import slots as slots_
from echo_ext.tasks.store import RUN_ENV, SCOPE_ENV

TAG = "ARC"
TYPE = "arc"  # its task type (unit.json tasks:types)
STORE = "requests"
LOST = 60  # seconds a started run may take to begin
TRIES = 3
POLL = 5
TAIL = 3000
BAD = re.compile(r"^(failed|too-slow|timeout|missing): (\S*:\S+)", re.M)
NOT_ENV = "ECHO_TESTS_NOT"
FIRST = "a foreground request goes first"
FIELDS = ("an arc task needs the fields tests (a list of ids), commit and callback (a command [unit, command, "
          "args...])")


class ArcError(echo_api.EchoError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- requests ---

def store(api):
    return api.store(STORE)


def load(api, n: int) -> dict | None:
    p = store(api).path / f"{n}.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def save(api, req: dict) -> None:
    store(api).write(f"{req['id']}.json", json.dumps(req, indent=1, ensure_ascii=False))


@contextlib.contextmanager
def changing(api, n: int):
    """The request read and written back under its key: serve and its runs never lose each other's change."""
    with store(api).lock(key=f"req-{n}"):
        req = load(api, n)
        yield req
        if req is not None:
            save(api, req)


def numbers(api) -> list[int]:
    return sorted(int(p.stem) for p in store(api).path.glob("*.json") if p.stem.isdigit())


def request(api, commit: str, tests: list[str], background: bool = False) -> int:
    """Queues a run of `tests` at `commit` on this set; its number. background: it yields to every other request
    (serve starts it only when no foreground one is queued) and its run borrows no parallel slots."""
    tests = list(dict.fromkeys(t for t in tests if t))
    if not tests:
        raise ArcError("a request needs at least one test id")
    sha = api.git("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}", check=False)
    if not sha:
        raise ArcError(f"no such commit: {commit}")
    with store(api).lock():
        n = max(numbers(api), default=0) + 1
        save(api, {"id": n, "commit": sha, "tests": tests, "build": str(api.set.path), "background": bool(background), "state": "queued",
                   "made": now(), "tries": 0, "slot": None, "path": None, "started": None, "ended": None,
                   "results": {}, "error": None, "waits": None, "log": None})
    return n


def is_background(req: dict) -> bool:
    return bool(req.get("background"))


def is_background(req: dict) -> bool:
    """A request without the key (made before it) is a foreground one."""
    return bool(req.get("background"))


def summary(req: dict) -> str:
    if req.get("error"):
        return f"ARC request {req['id']} at {req['commit'][:10]}: {req['error']}"
    bad = sorted(t for t, r in req["results"].items() if r != "passed")
    return (f"ARC request {req['id']} at {req['commit'][:10]}: {len(req['results']) - len(bad)} passed, {len(bad)} "
            f"failed" + (f" ({', '.join(bad)})" if bad else ""))


# --- slots ---

def borrow(api, n: int, commit: str) -> Path:
    with contextlib.redirect_stdout(io.StringIO()):
        return slots_.borrow(slots_.Slots(api), f"arc-{n}", commit, TAG)


def free(api, slot: int | None) -> None:
    if slot is None:
        return
    with contextlib.redirect_stdout(io.StringIO()):
        slots_.release(slots_.Slots(api), int(slot), force=True)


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
    with changing(api, n) as req:
        gone = (req["state"] == "running" and not running(api, n)
                or req["state"] == "starting" and age(req["started"]) > LOST and not running(api, n))
        if not gone:
            return
        slot = req["slot"]
        req["tries"] += 1
        req.update(slot=None, path=None, started=None)
        if req["tries"] >= TRIES:
            req.update(state="done", ended=now(), error=f"the run was lost {req['tries']} times")
        else:
            req["state"] = "queued"
    free(api, slot)


def start_run(api, n: int) -> None:
    warning = api.detach(api.command("arc", "exec", [str(n)]), log=store(api).path / f"{n}.exec.log")
    if warning:
        print(f"arc: request {n}: {warning}")


def waiting(api, n: int, why: str) -> None:
    """Request N waits, for `why`."""
    req = load(api, n)
    if req is not None and req["waits"] != why:
        with changing(api, n) as req:
            req["waits"] = why


def start(api, queue: list[dict]) -> bool:
    """The requests of `queue`, in order, onto free ARC slots. False when the oldest of them got none (it waits and
    says why): the ones behind it do not pass it."""
    for req in queue:
        n = req["id"]
        try:
            path = borrow(api, n, req["commit"])
        except echo_api.EchoError as e:
            waiting(api, n, str(e))
            return False
        slot = int(path.name)
        with changing(api, n) as req:
            req.update(state="starting", slot=slot, path=str(path), started=now(), waits=None)
        start_run(api, n)
    return True


def tick(api) -> None:
    """One round of serve: lost runs back in the queue, then the queued foreground requests onto free ARC slots, in
    order; the queued background ones, in order, only when no foreground one is left queued."""
    for n in numbers(api):
        req = load(api, n)
        if req and req["state"] in ("starting", "running"):
            lost(api, n)
    queued = [r for n in numbers(api) if (r := load(api, n)) and r["state"] == "queued"]
    background = [r for r in queued if is_background(r)]
    if not start(api, [r for r in queued if not is_background(r)]):
        for r in background:  # the foreground one that waits for a slot keeps it
            waiting(api, r["id"], FIRST)
        return
    start(api, background)


def serve(api) -> int:
    try:
        with store(api).lock(key="serve", wait=0):
            print(f"arc serve: pid {os.getpid()}", flush=True)
            while True:
                try:
                    tick(api)
                except echo_api.EchoError as e:
                    print(f"arc serve: {e}", flush=True)
                time.sleep(POLL)
    except echo_api.Busy:
        print("arc serve: another one runs", flush=True)
        return 1


# --- a run ---

def results_of(tests: list[str], code: int, out: str) -> dict:
    """{ID: result} from the run's output: the tests named on a RESULT: ID line have that result, the rest passed;
    a failed run that names none of them raises ArcError."""
    bad = {tid: res for res, tid in BAD.findall(out) if tid in tests}
    if code != 0 and not bad:
        raise ArcError(f"the tests run failed naming none of the tests (exit {code}): {out[-TAIL:].strip()}")
    return {t: bad.get(t, "passed") for t in tests}


def execute(api, n: int) -> int:
    """`arc exec N`: the request's run in its slot, holding the key run-N; the slot freed at the end."""
    with store(api).lock(key=f"run-{n}", wait=0):
        with changing(api, n) as req:
            if req is None or req["state"] != "starting":
                return 0  # declared lost meanwhile: not this run's any more
            req["state"] = "running"
        log = store(api).path / f"{n}.log"
        error, results = None, {}
        try:
            env = {k: v for k, v in api.env(req["build"]).items() if k not in (SCOPE_ENV, RUN_ENV, NOT_ENV)}
            alone = ["--parallel", "0"] if is_background(req) else []  # a background run holds its one slot only
            ids = [a for t in req["tests"] for a in ("--id", t)]
            r = api.run("tests", "run", [*alone, *ids], build=req["build"], root=req["path"],
                        env={**env, "ECHO_SLOT_TAG": TAG}, capture_output=True, text=True, encoding="utf-8",
                        errors="replace")
            out = r.stdout + r.stderr
            log.write_text(out, encoding="utf-8")
            results = results_of(req["tests"], r.returncode, out)
        except echo_api.EchoError as e:
            error = str(e)
        finally:
            free(api, req["slot"])
        with changing(api, n) as req:
            req.update(state="done", ended=now(), slot=None, path=None, results=results, error=error,
                       log=str(log))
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
            n = request(api, commit, tests)
        except ArcError as e:
            return {"block": str(e)}
        tasks(api, "field", tid, "request", str(n))
        req = load(api, n)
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
