"""ARC (auto revert check): runs given tests at a given commit on the slots tagged ARC and says, per test, whether it
passed. It knows nothing of who asks or why.

Requests: the clone's store arc:requests (every worktree sees them), N.json {id, commit, tests, build, state
(queued, starting, running, done), made, tries, slot, path, started, ended, results {ID: passed | failed | too-slow |
timeout | missing}, error, waits, log}; N.log the run's output. `build`: the set the requester ran on (a chain's):
the tests run on it. `explicit` (a repair request): the run is fresh (`tests run --force --allow-missing --report
FILE`) and every test's outcome comes from the run's report (passed, failed, too-slow, timeout, missing, skipped;
`unknown` when the report has no valid outcome for it), never assumed passed from silence.

serve (a runner service, runner:services) holds the store's key `serve` while it runs: one at a time. Each round
(`tick`): a request whose run is gone is freed and queued again, TRIES times at most, then an error; then the queued
ones in order go onto free slots tagged ARC (slots' `borrow` at the commit); the oldest that gets none waits and
`waits` says why (no slot tagged ARC: the slots setting `tags` gives them). A started run is a detached `arc exec N`:
it holds the store's key `run-N` while it runs, so a running request whose key is free lost its run; one still
starting after LOST seconds never got it. The run is `tests run --id ...` for the slot's worktree on the request's
set, with ECHO_SLOT_TAG=ARC (its parallel slots are ARC ones too) and without ECHO_TESTS_NOT (the ids are the
selection); a test it names on a `RESULT: ID` line (failed, too-slow, timeout, missing) has that result, every other
one passed; a run that fails naming none of them is the request's error. The slot is freed at the end.

Task type `arc` (agent tag arc): fields `tests` (ids), `commit`, `callback` (a command `[unit, command,
args...]`). Its prepare queues the request (field `request`) and answers `wait` while it is not done; bad fields or a
commit that is none answer `block`. Then a script agent runs (`arc show N`: the request into the run's log) and the
finish hands the results to the callback, JSON {task, request} on stdin: it passes, its output and the summary are the
task's result and the task is done; it fails, or the request has an error, the task is blocked (the callback is not
called then). Opened again after an error, the task queues a new request."""
import contextlib
import io
import json
import os
import re
import tempfile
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


def request(api, commit: str, tests: list[str], explicit: bool = False) -> int:
    """Queues a run of `tests` at `commit` on this set; its number. explicit: a fresh run, outcomes from its report
    (needs the tests unit api 3)."""
    tests = list(dict.fromkeys(t for t in tests if t))
    if not tests:
        raise ArcError("a request needs at least one test id")
    tests_api = api.of("tests").unit.contract
    if explicit and tests_api < 3:
        raise ArcError("an explicit request needs the tests unit api 3 (fresh runs with explicit per-test reports)")
    sha = api.git("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}", check=False)
    if not sha:
        raise ArcError(f"no such commit: {commit}")
    with store(api).lock():
        n = max(numbers(api), default=0) + 1
        save(api, {"id": n, "commit": sha, "tests": tests, "build": str(api.set.path), "state": "queued",
                   "made": now(), "tries": 0, "slot": None, "path": None, "started": None, "ended": None,
                   "results": {}, "error": None, "waits": None, "log": None, "explicit": bool(explicit),
                   "tests_api": tests_api})
    return n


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


def tick(api) -> None:
    """One round of serve: lost runs back in the queue, then the queued requests onto free ARC slots, in order."""
    for n in numbers(api):
        req = load(api, n)
        if req and req["state"] in ("starting", "running"):
            lost(api, n)
    for n in numbers(api):
        req = load(api, n)
        if not req or req["state"] != "queued":
            continue
        try:
            path = borrow(api, n, req["commit"])
        except echo_api.EchoError as e:
            with changing(api, n) as req:
                req["waits"] = str(e)
            return  # the oldest waits first
        slot = int(path.name)
        with changing(api, n) as req:
            req.update(state="starting", slot=slot, path=str(path), started=now(), waits=None)
        start_run(api, n)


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


OUTCOMES = ("passed", "failed", "too-slow", "timeout", "skipped")
EXPECTED_EXITS = (0, 1)  # tests run: 0 green, 1 some failed or not run


def explicit_results(tests: list[str], code: int, out: str, report: Path) -> dict:
    """{ID: result} from the run's JSON report: each requested test's own result. `missing` only for a discovery miss
    (`listed: false`); a listed test the adapter omitted is `incomplete`, an unknown value `unknown`. An unexpected
    exit code or no report is ArcError (an unsuccessful run is never a verdict)."""
    if code not in EXPECTED_EXITS:
        raise ArcError(f"the tests run exited {code}, not 0 or 1: {out[-TAIL:].strip()}")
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
        if res in OUTCOMES:
            out_map[t] = res
        elif res == "missing" and isinstance(r, dict) and r.get("listed") is False:
            out_map[t] = "missing"
        elif res == "missing":
            out_map[t] = "incomplete"  # listed, but the adapter did not report it
        else:
            out_map[t] = "unknown"
    return out_map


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
            explicit = bool(req.get("explicit"))
            new_tests = int(req.get("tests_api") or 0) >= 3
            if explicit and not new_tests:
                raise ArcError("an explicit request needs a tests unit api 3 build (this request is pinned to an older one)")
            with tempfile.TemporaryDirectory(prefix=f"arc-{n}-") as d:
                ids_file, report = Path(d) / "ids.txt", Path(d) / "report.json"
                ids_file.write_text("".join(t + "\n" for t in req["tests"]), encoding="utf-8")
                argv = (["--ids-file", str(ids_file)] if new_tests
                        else [a for t in req["tests"] for a in ("--id", t)])  # legacy build: the old invocation
                if explicit:
                    argv += ["--force", "--allow-missing", "--report", str(report)]
                r = api.run("tests", "run", argv, build=req["build"], root=req["path"],
                            env={**env, "ECHO_SLOT_TAG": TAG}, capture_output=True, text=True, encoding="utf-8",
                            errors="replace")
                out = r.stdout + r.stderr
                log.write_text(out, encoding="utf-8")
                results = (explicit_results(req["tests"], r.returncode, out, report) if explicit
                           else results_of(req["tests"], r.returncode, out))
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
