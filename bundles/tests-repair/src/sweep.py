"""The test sweep: tests-repair's runner service (runner:services `sweep`, the command `tests-repair serve`) runs the
stalest tests of the clone at the dev branch's head and hands their reds to a tests-repair chain. `tests-repair
sweep` prints it.

While the project setting `sweep` is off the service does nothing. On, it runs one sweep after another:
- start: the dev branch's head as a commit SHA, pinned for the whole sweep;
- listing, at that commit, through ARC: a background listing request (`arc request --list --background`): ARC lists
  the tests (`tests list --json`) in one of its slots at the SHA, admitted as a run is (never before a task's queued
  request; the slot held under ARC's own reservation by its own run and given back by it), so the tests are the
  commit's own (a test new on dev is seen, a deleted one is not, the perma red marks are the commit's) and the sweep
  never touches a slot itself. Taken: the `sweep_size` tests with the oldest last run (`last.at`, any commit; never
  run is the oldest; ties by id), excluding perma reds, reds waiting for quota and tests already given to
  a work task still going (`repair_tests`) or to a tests-repair task not finished (its `tests`), so a red waiting for its
  repair is not swept and handed over again, nor one the last sweep gave up (`unresolved`), so a test that cannot be
  run does not lead every sweep;
- batches, planned then: the tests stalest first in their groups (a group's tests always in one batch), each batch
  about BATCH seconds (the tests' median, else their last time, else their speed's limit, plus each group's
  preparation once; a group longer than that is a batch of its own). Each batch runs with `--budget auto`: the run
  sizes its budget at the commit from the tests it takes (their too-slow bounds, their groups' preparation once and a
  margin), so only a genuine hang times out;
- one request in flight: an explicit background ARC request at the sweep's commit (`arc request --explicit
  --background --budget auto --key K`). ARC starts it only when no task's request waits and runs it in one slot, so
  task requests always go first and the sweep uses ARC's slots when they have time; a sweep may take hours;
- a finished request is settled once (settle): the outcomes that say something (passed, failed, too-slow, timeout,
  skipped, missing: not in the commit) are kept. What it left (an error, no report proof, tests without an outcome:
  incomplete, never started; unknown) is asked again, for those tests only, at the sweep's commit, after a backoff
  (BACKOFF, doubled, at most MAX_BACKOFF), as long as it takes: the sweep never moves to another commit with work
  left. While a job waits for its retry the next ready one goes. A job that failed TRIES times or more is `blocked`:
  the summaries say so with its error and its next try, and `tests-repair sweep --give-up` gives the blocked jobs of
  the current sweep up (the intent names them; the service, which wakes for it, marks them `give_up`): a marked job
  is never asked again, but its request in flight (or one asked under its key before a stop) is waited for and
  settled first, so a red it finds is kept and no other request starts beside it; then what is still left of a
  batch becomes `unresolved` (never ran, never red), a listing left gives the sweep no test;
- a finished request is taken (`arc take N`: ARC removes it) once what it settled is saved: the job's `spent` names
  it until then, so a stop in between takes it at the next step (the listing's too, its rows read before with `arc
  rows N`); a take that fails is said, never the sweep's (ARC's backstop removes a finished request nobody took);
- end, when every batch is done: failed, too-slow and timeout go to a released tests-repair task (fields
  `tests`, `commit`, `work_model_tag` high). At most `sweep_tasks_per_day` tasks are made in any 24 hours (default 2).
  Beyond that, the reds wait separately. When quota frees, even between sweeps, one task takes all waiting reds
  with the first contributing sweep's dev SHA. Repair runs them again at the dev head before planning.
  The next sweep starts `sweep_pause` seconds after the last ended (default 600), at most `sweep_per_day` starts
  in any 24 hours (default 4). 0 lifts a limit. A sweep that ran nothing waits IDLE seconds first. The tests
  a sweep left unresolved (`skip`) are left out of the next selection only: a later one takes them again, so a test
  that could not be run at one commit is not shut out for good.

State: the clone's store tests-repair:sweep, sweep.json {next (the next sweep's number), current, last (the last
finished sweep), pending (reds waiting for repair, with the first sweep's id, token and commit),
skip (its unresolved tests, until the next selection)}; a sweep {id, token, commit, started, ended, listing (a job), tests (None while not listed), batches
[a job with its tests], results {ID: outcome}, unresolved {ID: why}, gave_up, reds, task, task_state, task_error};
a job {attempt, asked, request, retry, errors, give_up, done, ended, spent}. The service is its only writer (`--give-up` writes an
intent, give-up.json, the service applies). Each change is saved before the next step, and every effect outside is
idempotent by a key, so a runner stopped at any point (its `arc request` or `tasks add` process may outlive it)
resumes the same sweep (same commit, the jobs left) and never makes a thing twice:
- a job's request has the key TOKEN.list.aATTEMPT or TOKEN.bINDEX.aATTEMPT, saved as `asked` before ARC is asked:
  after a stop that job is asked again and ARC answers with the request made with its key; no other job is asked
  while one is. A request read back must be the job's (its key, commit, tests, list, explicit, background and
  budget), else the number is not ours any more (ARC lost the request and gave the number again) and the job asks
  anew; a request ARC no longer has is asked anew too; a finished one is read, never run again;
- the repair task is `tasks add --key TOKEN`: one task per handover. The end and any addition to
  pending are saved together. Saving the task body in `sending` freezes the handover until release is saved.
  A conflict under the token stops the handover (`task_error`) with the sweep or pool in place. Only the unchanged
  draft is released (`tasks release --key TOKEN`). `task_state` is the status found after, never assumed.
serve holds the store's key `serve` while it runs: one sweep a clone, however many runners serve it (another one says
so and ends; its runner starts it again a minute later)."""
import json
import os
import time
from datetime import datetime, timedelta, timezone

from echo import api as echo_api
from echo_ext.tests import engine as tests_engine

from . import repair

STORE = "sweep"  # unit.json data: the clone's
FILE = "sweep.json"
GIVE_UP = "give-up.json"  # `sweep --give-up`'s intent: {token, jobs (their names), at}
SERVE = "serve"  # the store's key the running service holds
SIZE = 300  # the setting sweep_size's default
POLL = 30.0  # seconds: the request in flight is not done yet, or a round failed
WAKE = 5.0  # seconds: how often a waiting service looks for a give-up intent
IDLE = 600.0  # seconds: nothing to sweep, the last sweep ran nothing, or the handover is refused
PAUSE = 600.0  # the setting sweep_pause's default: seconds from a sweep's end to the next one's start
PER_DAY = 4  # the setting sweep_per_day's default: sweeps started in any 24 hours (0: no limit)
TASKS_PER_DAY = 2  # the setting sweep_tasks_per_day's default: repair tasks made in any 24 hours (0: no limit)
DAY = timedelta(hours=24)
OFF = 3600.0  # seconds: the setting sweep is off
BATCH = 180.0  # seconds of the tests' measured time a batch holds (whole groups; at least one)
TRIES = 3  # a job that failed this many times is blocked (it is still tried, after its backoff)
BACKOFF = 60.0  # seconds before a job's second request; doubled for each one after
MAX_BACKOFF = 3600.0
AUTO = "auto"  # a batch's budget: sized by its run (arc request --budget auto)
MODEL_TAG = "high"  # the repair chain's work tasks
TITLE = "Repair the red tests of test sweep #{}"
SAYS = ("passed", "failed", "too-slow", "timeout", "skipped", "missing")  # outcomes a request's report settles
RAN = ("passed", "failed", "too-slow", "timeout", "skipped")  # the outcomes of a test that ran


class SweepError(echo_api.EchoError):
    pass


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


def stamp(text) -> datetime | None:
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


# --- the state ---

def store(api):
    return api.store(STORE)


def read(api) -> dict:
    p = store(api).path / FILE
    try:
        state = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"next": 1, "current": None, "last": None}
    except ValueError as e:
        raise SweepError(f"{p}: not a sweep state ({e}); move it away to start over") from None
    if not isinstance(state, dict):
        raise SweepError(f"{p}: not a sweep state; move it away to start over")
    return state


def write(api, state: dict) -> None:
    store(api).write(FILE, json.dumps(state, indent=1, ensure_ascii=False))


def job(**more) -> dict:
    return {"attempt": 0, "asked": None, "request": None, "retry": None, "errors": [], "give_up": None, "done": False,
            "ended": None, "spent": None, **more}


def jobs(sweep: dict) -> list[dict]:
    """The sweep's jobs: its listing until it is done, then its batches."""
    return [sweep["listing"]] if sweep["tests"] is None else sweep["batches"]


def name_of(sweep: dict, j: dict) -> str:
    return "list" if j is sweep["listing"] else f"b{sweep['batches'].index(j)}"


def key_of(sweep: dict, j: dict) -> str:
    return f"{sweep['token']}.{name_of(sweep, j)}.a{j['attempt']}"


def in_flight(sweep: dict) -> dict | None:
    """The job whose request is asked or made: one at most."""
    return next((j for j in jobs(sweep) if not j["done"] and (j["asked"] or j["request"] is not None)), None)


def ready(sweep: dict, at: datetime) -> dict | None:
    """The job to step now: the one in flight, else the first not done that is given up or whose retry is due."""
    return in_flight(sweep) or next((j for j in jobs(sweep) if not j["done"]
                                     and (j.get("give_up") or (stamp(j["retry"]) or at) <= at)), None)


def job_named(sweep: dict, name: str) -> dict | None:
    return next((j for j in [sweep["listing"]] + sweep["batches"] if name_of(sweep, j) == name), None)


def blocked(sweep: dict) -> list[dict]:
    """The jobs not done that failed TRIES times or more (still tried, in flight or after their backoff)."""
    return [j for j in jobs(sweep) if not j["done"] and j["attempt"] >= TRIES]


# --- the limits ---

def setting(api, name: str, default: float) -> float:
    v = api.settings.get(name)
    return float(default if v is None else v)


def within_day(stamps, at: datetime) -> list[str]:
    """The stamps of the last 24 hours before AT, oldest first."""
    return sorted(t for t in (stamps or []) if (d := stamp(t)) and at - d < DAY)


def quota_wait(stamps, limit: float, at: datetime) -> float:
    """Seconds until fewer than LIMIT of STAMPS fall in the last 24 hours (0: now; no limit when LIMIT is 0)."""
    held = within_day(stamps, at)
    if not limit or len(held) < limit:
        return 0.0
    return max((stamp(held[-int(limit)]) + DAY - at).total_seconds(), 1.0)


def start_wait(api, state: dict, at: datetime) -> tuple[float, str]:
    """Seconds before a new sweep may start, and why: sweep_pause from the last sweep's end, sweep_per_day sweeps
    started in the last 24 hours. (0, "") when it may start now."""
    last = state.get("last")
    ended = stamp(last.get("ended")) if last else None
    pause_ = setting(api, "sweep_pause", PAUSE)
    waits = [(quota_wait(state.get("started_at"), setting(api, "sweep_per_day", PER_DAY), at),
              f"{int(setting(api, 'sweep_per_day', PER_DAY))} sweeps in 24 hours (sweep_per_day)")]
    if ended:
        waits.append(((ended + timedelta(seconds=pause_) - at).total_seconds(), f"the pause (sweep_pause {pause_:g}s)"))
    wait, why = max(waits)
    return (wait, why) if wait > 0 else (0.0, "")


def task_wait(api, state: dict, at: datetime) -> float:
    """Seconds before the sweep may make a repair task: sweep_tasks_per_day tasks in the last 24 hours."""
    return quota_wait(state.get("tasks_at"), setting(api, "sweep_tasks_per_day", TASKS_PER_DAY), at)


# --- a new sweep ---

def start(api, state: dict) -> dict:
    """A new sweep at the dev branch's head, its commit pinned and saved as the current one; not listed yet."""
    n = int(state.get("next") or 1)
    sweep = {"id": n, "token": f"sweep-{n}-{os.urandom(8).hex()}", "commit": repair.dev_commit(),
             "started": iso(now()), "ended": None, "listing": job(), "tests": None, "batches": [], "results": {},
             "unresolved": {}, "gave_up": None, "reds": None, "task": None, "task_state": None, "task_error": None}
    state.update(current=sweep, next=n + 1, started_at=within_day(state.get("started_at"), now()) + [sweep["started"]])
    write(api, state)
    return sweep


def in_hand(state: dict) -> set[str]:
    """The tests a repair has in hand (given to a work task still going, or to a tests-repair task not finished) and
    the ones the last sweep left unresolved (`skip`: this selection only)."""
    held = repair.taken()
    for t in repair.flow.tasks("list", "--type", repair.TYPE) or []:
        if t["status"] not in repair.flow.GONE:
            held |= {i for i in (t["fields"].get("tests") or []) if isinstance(i, str)}
    return held | set(state.get("skip") or []) | set((state.get("pending") or {}).get("reds", []))


def last_at(row: dict) -> str:
    """When the test last ran (the journal's local time, which sorts as text); "" when it never ran: the oldest."""
    last = row.get("last")
    at = last.get("at") if isinstance(last, dict) else None
    return at if isinstance(at, str) else ""


def stalest(rows: list[dict], size: int, held: set[str]) -> list[dict]:
    """The SIZE rows with the oldest last run, oldest first, none of HELD."""
    rows = sorted((r for r in rows if r["id"] not in held), key=lambda r: (last_at(r), r["id"]))
    return rows[:size]


def seconds(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None


def limits() -> dict:
    return tests_engine.limits_of(repair.flow.API.of("tests").settings)


def cost(row: dict, limits_: dict) -> float:
    """The test's measured time: its median, else its last time, else its speed's limit (a new test: very-slow's)."""
    last = row.get("last") if isinstance(row.get("last"), dict) else {}
    for v in (row.get("median"), last.get("seconds")):
        if seconds(v) is not None:
            return seconds(v)
    speed = row.get("speed") if row.get("speed") in tests_engine.SPEED else None
    return tests_engine.Test(row["id"], row["id"].split(":", 1)[0], row.get("file") or "", frozenset(),
                             speed=tests_engine.Speed(speed)).limit(limits_)


def plan(rows: list[dict], limits_: dict) -> list[dict]:
    """The batches of ROWS (stalest first): whole groups in the order of their stalest test, about BATCH seconds each
    with each group's preparation (`setup`) once."""
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(r.get("group") or r["id"], []).append(r)
    parts, part, spent = [], [], 0.0
    for g in groups.values():
        c = sum(cost(r, limits_) for r in g) + max(seconds(r.get("setup")) or 0.0 for r in g)
        if part and spent + c > BATCH:
            parts.append(part)
            part, spent = [], 0.0
        part += g
        spent += c
    if part:
        parts.append(part)
    return [job(tests=[r["id"] for r in p]) for p in parts]


def take(api, state: dict, sweep: dict, rows: list) -> None:
    """The sweep's tests and batches from the listing ROWS at its commit (none to take: no batch)."""
    rows = [r for r in rows if isinstance(r, dict) and repair.valid_id(r.get("id"))]
    rows = stalest(rows, int(api.settings.get("sweep_size", SIZE)), in_hand(state))
    sweep["tests"] = [r["id"] for r in rows]
    sweep["batches"] = plan(rows, limits())
    state["skip"] = []  # the last sweep's unresolved were left out of this selection: the next one may take them


# --- a job's request ---

def outstanding(sweep: dict, j: dict) -> list[str]:
    """The batch's tests with no outcome yet that are not unresolved."""
    return [t for t in j["tests"] if t not in sweep["results"] and t not in sweep["unresolved"]]


def wanted(sweep: dict, j: dict) -> dict:
    """What the job's request is: the fields of ARC's request its key must match."""
    if j is sweep["listing"]:
        return {"commit": sweep["commit"], "tests": [], "list": True, "explicit": False, "background": True,
                "budget": None}
    return {"commit": sweep["commit"], "tests": outstanding(sweep, j), "list": False, "explicit": True,
            "background": True, "budget": AUTO}


def ask(sweep: dict, j: dict) -> int:
    """The job's background ARC request at the sweep's commit, under its key: the request made with the key if there
    is one (a retry after a stop), else a new one; its number."""
    key, want = key_of(sweep, j), wanted(sweep, j)
    if want["list"]:
        req = repair.read_json("arc", "request", "--commit", sweep["commit"], "--list", "--background", "--key", key,
                               "--json", label="arc request --list")
    else:
        with repair.ids_file(want["tests"]) as path:
            req = repair.read_json("arc", "request", "--commit", sweep["commit"], "--ids-file", path, "--explicit",
                                   "--background", "--budget", AUTO, "--key", key, "--json", label="arc request")
    return int(req["id"])


def arc_json(*args: str):
    """`arc ARGS` as JSON; None when ARC has no such request."""
    r = repair.flow.echo("arc", *args, check=False)
    if r.returncode:
        if "no such request" in r.stdout + r.stderr:
            return None
        raise SweepError(f"`arc {' '.join(args)}` failed: " + (r.stdout + r.stderr).strip()[-repair.flow.TAIL:])
    try:
        return json.loads(r.stdout)
    except ValueError:
        raise SweepError(f"`arc {' '.join(args)}` gave no JSON: {r.stdout.strip()[-repair.flow.TAIL:]}") from None


def ours(sweep: dict, j: dict, req: dict) -> bool:
    """REQ is the job's request: its key, and so its commit, tests and mode."""
    if req.get("key") != key_of(sweep, j):
        return False  # ARC lost ours and gave its number to another request
    differs = [k for k, v in wanted(sweep, j).items() if req.get(k, False if k == "list" else None) != v]
    if differs:
        raise SweepError(f"ARC request {req['id']} has the key {req['key']} but another {', '.join(differs)}")
    return True


def settle(req: dict, left: list[str]) -> tuple[dict, str | None]:
    """A finished explicit request for the tests LEFT: (the outcomes it settled, why it left the rest; None when it
    left none). An error or no report proof settles nothing."""
    if req.get("error"):
        return {}, str(req["error"])
    if int(req.get("report_version") or 0) < repair.REPORT_VERSION:
        return {}, f"ARC request {req['id']} carries no explicit report proof (run by an older ARC service?)"
    got = req.get("results") or {}
    said = {t: got[t] for t in left if got.get(t) in SAYS}
    unsettled = [t for t in left if t not in said]
    if not unsettled:
        return said, None
    kinds = sorted({str(got.get(t) or "no outcome") for t in unsettled})
    return said, f"ARC request {req['id']}: {len(unsettled)} test(s) without an outcome ({', '.join(kinds)})"


def listing_of(req: dict) -> tuple[list | None, str | None]:
    """A finished listing request: (its rows, None), or (None, why it gave none)."""
    if req.get("error"):
        return None, str(req["error"])
    if not isinstance(req.get("listed"), int):
        return None, f"ARC request {req['id']} kept no listing"
    try:
        rows = arc_json("rows", str(req["id"]))
    except SweepError as e:
        return None, str(e)
    if not isinstance(rows, list):
        return None, f"ARC request {req['id']}: its rows are gone"
    return rows, None


def hand_back(api, state: dict, sweep: dict) -> None:
    """The finished requests whose outcome is saved (a job's `spent`; a listing an older sweep left with `dropped`
    False) are taken from ARC (`arc take N`: removed); one ARC no longer has is gone already. A take that fails is said
    and left to ARC's backstop, never retried: the sweep goes on."""
    for j in [sweep["listing"], *(sweep.get("batches") or [])]:
        n = j.get("spent")
        if n is None and j.get("dropped") is False:
            n = j.get("request")
        if n is None:
            continue
        try:
            arc_json("take", str(n))
        except SweepError as e:
            print(f"tests-repair sweep: {e} (ARC's backstop removes it)", flush=True)
        j["spent"] = None
        j.pop("dropped", None)
        write(api, state)


def waive(sweep: dict, j: dict, why: str | None = None) -> None:
    """A job given up: what it still has left is unresolved (a batch) or no test (the listing); WHY: what its request
    just read left, else its last error."""
    tries = j["attempt"] + (1 if why is not None else 0)
    reason = f"given up after {tries} tries: {why or (j['errors'][-1] if j['errors'] else 'no outcome')}"
    if j is sweep["listing"]:
        sweep.update(tests=[], batches=[], gave_up=reason)
    else:
        sweep["unresolved"].update({t: reason for t in outstanding(sweep, j)})
    if why is not None:
        j["errors"] = (j["errors"] + [why])[-TRIES:]
        j["attempt"] = tries
    j.update(asked=None, retry=None, done=True, ended=iso(now()))


def failed(j: dict, why: str) -> None:
    """The job is asked again later: its error kept, the next attempt after its backoff."""
    j["errors"] = (j["errors"] + [why])[-TRIES:]
    j["attempt"] += 1
    j.update(asked=None, request=None)
    j["retry"] = iso(now() + timedelta(seconds=min(BACKOFF * 2 ** (j["attempt"] - 1), MAX_BACKOFF)))


def step(api, state: dict, sweep: dict) -> float | None:
    """One step of the job to step now: the seconds to wait before the next one; None when every job is done."""
    hand_back(api, state, sweep)
    if sweep["tests"] is not None and all(j["done"] for j in sweep["batches"]):
        return None
    at = now()
    j = ready(sweep, at)
    if j is None:  # every job left waits for its retry
        return max(0.0, min((stamp(x["retry"]) - at).total_seconds() for x in jobs(sweep) if not x["done"]))
    if j["request"] is None and j.get("give_up"):  # never asked again; one asked before a stop is still read
        req = arc_json("show", "--key", j["asked"]) if j["asked"] else None
        if req is None:
            waive(sweep, j)
            write(api, state)
            return 0.0
        j["request"] = int(req["id"])
        write(api, state)
    if j["request"] is None:
        j.update(asked=key_of(sweep, j), retry=None)
        write(api, state)  # the intent first: after a stop this job is asked again (its key), never another one
        j["request"] = ask(sweep, j)
        write(api, state)
    req = arc_json("show", str(j["request"]))
    if req is None or not ours(sweep, j, req):  # gone, or the number is another's now: ask anew, same key
        j["request"] = None
        write(api, state)
        return 0.0
    if req.get("state") != "done":
        return POLL
    j["spent"] = req["id"]  # saved with what it settled: taken from ARC at the next step
    if j is sweep["listing"]:
        rows, why = listing_of(req)
        if why is None:
            take(api, state, sweep, rows)
    else:
        said, why = settle(req, outstanding(sweep, j))
        sweep["results"].update(said)
    if why is None:
        j.update(asked=None, done=True, ended=iso(now()))
    elif j.get("give_up"):
        waive(sweep, j, why)
    else:
        failed(j, why)
    write(api, state)
    return 0.0


def give_up(api, state: dict) -> None:
    """Apply `sweep --give-up` (its intent file) to the sweep it was given for: the jobs it names are marked
    `give_up` (step then settles a request of theirs in flight and waives what is left), saved before the intent is
    removed."""
    p = store(api).path / GIVE_UP
    try:
        intent = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except ValueError:
        intent = None
    sweep = state.get("current")
    if sweep and isinstance(intent, dict) and intent.get("token") == sweep["token"]:
        for name in intent.get("jobs") or []:
            j = job_named(sweep, str(name))
            if j is not None and not j["done"] and not j.get("give_up"):
                j["give_up"] = str(intent.get("at") or iso(now()))
        write(api, state)
    p.unlink()


# --- the end of a sweep ---

def reds(sweep: dict) -> list[str]:
    """The tests the sweep saw red (failed, too-slow, timeout); no outcome is no red."""
    return [t for t in sweep["tests"] or [] if sweep["results"].get(t) in repair.RED]


def tally(sweep: dict) -> dict:
    """{selected, ran, red, missing, unresolved, left}: the sweep's tests by what became of them."""
    got = sweep["results"]
    out = {"selected": len(sweep["tests"] or []), "ran": sum(1 for r in got.values() if r in RAN),
           "red": len(reds(sweep)), "missing": sum(1 for r in got.values() if r == "missing"),
           "unresolved": len(sweep.get("unresolved") or {})}
    out["left"] = out["selected"] - out["ran"] - out["missing"] - out["unresolved"]
    return out


def task_body(sweep: dict, pooled: bool) -> str:
    red = sweep["reds"]
    if pooled:
        return (f"{len(red)} tests failed, ran too slowly or timed out in test sweeps starting with "
                f"#{sweep['id']} at {sweep['commit'][:10]}. The commit is that first sweep's dev head. "
                "This task runs them again at the current dev head before planning repairs.")
    n = tally(sweep)
    besides = ([f"{n['missing']} were not in that commit"] if n["missing"] else []) \
        + ([f"{n['unresolved']} could not be run"] if n["unresolved"] else [])
    return (f"Test sweep #{sweep['id']} took {n['selected']} test(s) at {sweep['commit'][:10]} (the dev branch's head "
            f"then) and ran {n['ran']} of them through ARC there" + (f" ({'; '.join(besides)})" if besides else "")
            + f"; {len(red)} were red (failed, too-slow or timeout). This task runs them again at the dev branch's "
            "head now: the ones that pass are recorded flaky, the rest are repaired by its chain.")


def make_task(sweep: dict) -> int:
    """The saved sweep or frozen pool determines the whole keyed request, including its body."""
    with repair.text_file(json.dumps(sweep["reds"])) as path:
        made = repair.flow.tasks("add", TITLE.format(sweep["id"]), "--type", repair.TYPE, "--key", sweep["token"],
                                 "--field-file", f"tests={path}", "--field", f"commit={json.dumps(sweep['commit'])}",
                                 "--field", f"work_model_tag={json.dumps(MODEL_TAG)}", "--body", sweep["sending"])
    return int(made["id"])


def status_of(tid: int) -> str:
    return str((repair.flow.tasks("show", str(tid)) or {}).get("status"))


def release(sweep: dict) -> str:
    """Release the sweep's task while it is a draft (only the one made with its token, unchanged); the status found
    after."""
    if status_of(sweep["task"]) == "draft":
        repair.flow.tasks("release", str(sweep["task"]), "--key", sweep["token"])
    return status_of(sweep["task"])


def publish(api, state: dict, source: dict) -> bool:
    """Make and release a saved handover. Save its id and quota charge together before release."""
    if not source.get("sending"):
        source["sending"] = task_body(source, pooled=source is state.get("pending"))
        write(api, state)  # pin the choice of payload even if settings change during a stop
    try:
        if source["task"] is None:
            source["task"] = make_task(source)
            at = now()
            state["tasks_at"] = within_day(state.get("tasks_at"), at) + [iso(at)]
            write(api, state)
        source["task_state"] = release(source)
    except repair.flow.FlowError as e:
        source["task_error"] = str(e)[-repair.flow.TAIL:]
        write(api, state)
        return False
    del source["sending"]
    source["task_error"] = None
    return True


def hand_over(api, state: dict, sweep: dict) -> bool:
    """Finish atomically with queuing the reds, including a v3.3.1 sweep left current with held."""
    sweep["reds"] = reds(sweep)
    sweep.pop("held", None)
    if sweep["reds"]:
        if sweep["task"] is None and not sweep.get("sending") and (
                state.get("pending") or task_wait(api, state, now())):
            pending = state.setdefault("pending", {"id": sweep["id"], "token": sweep["token"],
                                                   "commit": sweep["commit"], "reds": [], "task": None})
            pending["reds"].extend(sweep["reds"])  # in_hand excludes all earlier additions
        elif not publish(api, state, sweep):
            return False
    sweep["ended"] = iso(now())
    state.update(last=sweep, current=None, skip=sorted(sweep.get("unresolved") or {}))
    write(api, state)
    return True


def flush(api, state: dict) -> bool:
    """No sweep advances while the keyed payload is in flight, even across a restart."""
    pending = state["pending"]
    if not publish(api, state, pending):
        return False
    last = state["last"]
    if last["reds"] and last["task"] is None:
        last.update(task=pending["task"], task_state=pending["task_state"])
    del state["pending"]
    write(api, state)
    return True


# --- the service ---

def round_(api) -> float:
    """One step of the sweep (the caller holds `serve`): the seconds to wait before the next."""
    state = read(api)
    give_up(api, state)
    pending = state.get("pending")
    if pending and (pending.get("sending") or not task_wait(api, state, now())):
        return 0.0 if flush(api, state) else IDLE
    wait = advance(api, state)
    if wait and state.get("pending"):
        return min(wait, task_wait(api, state, now()))
    return wait


def advance(api, state: dict) -> float:
    """Advance the sweep independently of the repair quota."""
    if not state.get("current"):
        wait, _ = start_wait(api, state, now())
        if wait:
            return min(wait, OFF)
    sweep = state.get("current") or start(api, state)
    wait = step(api, state, sweep)
    if wait is not None:
        return wait
    if not sweep["tests"] and not sweep["gave_up"]:
        state.update(current=None, next=sweep["id"])  # nothing to take: no sweep spent
        write(api, state)
        return IDLE
    if not hand_over(api, state, sweep):
        return IDLE
    return 0.0 if tally(sweep)["ran"] else IDLE  # the next round waits for sweep_pause (start_wait)


def pause(api, wait: float) -> None:
    """Wait WAIT seconds, or less: a give-up intent written meanwhile is applied at once (looked for every WAKE)."""
    end = time.monotonic() + wait
    while (left := end - time.monotonic()) > 0 and not (store(api).path / GIVE_UP).exists():
        time.sleep(min(left, WAKE))


def serve(api) -> int:
    """`tests-repair serve`: the runner service."""
    if not api.settings.get("sweep"):
        print("tests-repair sweep: off (the setting sweep): nothing to do", flush=True)
        while True:
            time.sleep(OFF)
    try:
        with store(api).lock(key=SERVE, wait=0):
            print(f"tests-repair sweep: pid {os.getpid()}", flush=True)
            while True:
                try:
                    wait = round_(api)
                except (echo_api.EchoError, repair.flow.FlowError, OSError) as e:
                    print(f"tests-repair sweep: {e}", flush=True)
                    wait = POLL
                pause(api, wait)
    except echo_api.Busy:
        print("tests-repair sweep: another one runs in this clone", flush=True)
        return 1


# --- what it says ---

def ask_give_up(api) -> str:
    """`sweep --give-up`: the intent for the service; what it gives up."""
    cur = read(api).get("current")
    stuck = blocked(cur) if cur else []
    if not stuck:
        raise SweepError(f"nothing is blocked: a job is blocked once it failed {TRIES} times (`tests-repair sweep` "
                         "says so)")
    store(api).write(GIVE_UP, json.dumps({"token": cur["token"], "jobs": [name_of(cur, j) for j in stuck],
                                          "at": iso(now())}))
    what = ("its listing" if cur["tests"] is None
            else f"{sum(len(outstanding(cur, j)) for j in stuck)} test(s) of {len(stuck)} blocked batch(es)")
    return (f"sweep #{cur['id']}: {what} given up at the service's next round (a request of theirs in flight is "
            "read first)")


def held_info(api, state: dict, at: datetime) -> dict | None:
    """Reds waiting independently of the sweep, or still held by the previous service version."""
    cur = state.get("current") or {}
    pending = state.get("pending") or (cur if cur.get("held") else None)
    if not pending:
        return None
    sending = pending.get("sending")
    wait = 0 if sending else task_wait(api, state, at)
    why = pending.get("task_error") or ("handover in progress" if sending else "sweep_tasks_per_day")
    return {"count": len(pending["reds"]), "why": why, "at": iso(at + timedelta(seconds=wait))}


def held_text(held: dict) -> str:
    return f"{held['count']} red test(s) waiting for repair until {held['at']} ({held['why']})"


def view(api) -> dict:
    """The current sweep and the last one, as `sweep --json` prints them: {on, current, waiting, blocked, last, next, held};
    `waiting` is the ARC request in flight ({id, state, waits}) or None, `blocked` the blocked jobs ({job, tries,
    retry, error})."""
    state = read(api)
    cur, waiting = state.get("current"), None
    j = in_flight(cur) if cur else None
    if j and j["request"] is not None:
        req = arc_json("show", str(j["request"])) or {}
        waiting = {"id": j["request"], "state": req.get("state", "gone"), "waits": req.get("waits")}
    stuck = [{"job": name_of(cur, b), "tries": b["attempt"], "retry": b["retry"],
              "error": b["errors"][-1] if b["errors"] else None, "giving_up": bool(b.get("give_up"))}
             for b in (blocked(cur) if cur else [])]
    at = now()
    wait, why = (0.0, "") if cur else start_wait(api, state, at)
    return {"on": bool(api.settings.get("sweep")), "current": cur, "waiting": waiting, "blocked": stuck,
            "last": state.get("last"),
            "next": {"at": iso(at + timedelta(seconds=wait)), "why": why} if wait else None,
            "held": held_info(api, state, at)}


def report(api) -> list[dict]:
    """versions:report: the current sweep and the last one as `dev` cards (the pipeline of `versions status` and
    Studio): its commit, tests ran of all (the progress), reds so far, what it waits for. Read only, no ARC call: the
    request in flight is named, its state is `sweep`'s."""
    state = read(api)
    cur, last, items = state.get("current"), state.get("last"), []
    at = now()
    if cur:
        n = tally(cur) if cur["tests"] is not None else None
        j = in_flight(cur)
        if cur["tests"] is None:
            status = "listing its tests" + (f" (ARC request {j['request']})" if j and j["request"] is not None else "")
        elif all(b["done"] for b in cur["batches"]):
            status = "every batch done: its reds go to a tests-repair task" + (
                f"; refused: {cur['task_error']}" if cur.get("task_error") else "")
        elif j and j["request"] is not None:
            status = f"running: ARC request {j['request']}"
        else:
            status = "waiting for ARC to be free"
        stuck = [name_of(cur, b) for b in blocked(cur)]
        items.append({"id": f"sweep {cur['id']}", "title": f"test sweep at {cur['commit'][:10]}", "state": status,
                      "detail": (counts(cur) if n else "") + (f"; blocked: {', '.join(stuck)}" if stuck else ""),
                      "since": cur["started"],
                      **({"progress": {"done": n["selected"] - n["left"], "total": n["selected"]}}
                         if n and n["selected"] else {})})
    if last:
        task = last.get("task")
        items.append({"id": f"sweep {last['id']}", "title": f"last test sweep at {last['commit'][:10]}",
                      "state": f"ended, repair task #{task}" if task else (
                          "ended, reds queued for repair" if last.get("reds") else "ended, no reds: no task"),
                      "detail": f"its listing given up ({last['gave_up']})" if last.get("gave_up") else counts(last),
                      "since": last["ended"]})
    if not cur and api.settings.get("sweep"):
        wait, why = start_wait(api, state, at)
        items.insert(0, {"id": "sweep", "title": "test sweep",
                         "state": f"next at {iso(at + timedelta(seconds=wait))}: {why}" if wait
                         else "starting at the service's next round"})
    held = held_info(api, state, at)
    if held:
        items[0]["state"] += f"; {held_text(held)}"
    return [{"stage": "dev", "items": items}] if items else []


def counts(sweep: dict) -> str:
    """What became of a sweep's tests, as both summaries say it."""
    n, red, unresolved = tally(sweep), reds(sweep), sweep.get("unresolved") or {}
    text = f"{n['ran']} of {n['selected']} tests ran, {n['red']} red" + (f" ({', '.join(red)})" if red else "")
    if n["missing"]:
        text += f", {n['missing']} not in the commit"
    if unresolved:
        text += f", {len(unresolved)} unresolved ({next(iter(unresolved.values()))})"
    if n["left"] and not sweep.get("ended"):
        text += f", {n['left']} to run"
    return text


def text(v: dict) -> str:
    lines = [] if v["on"] else ["the sweep is off (tests-repair setting sweep)"]
    cur, last = v["current"], v["last"]
    if cur:
        what = "listing its tests" if cur["tests"] is None else counts(cur) + " so far"
        lines.append(f"sweep #{cur['id']} at {cur['commit'][:10]} since {cur['started']}: {what}")
        w = v["waiting"]
        if w:
            lines.append(f"  waiting: ARC request {w['id']} {w['state']}" + (f": {w['waits']}" if w["waits"] else ""))
        elif cur["tests"] is not None and all(j["done"] for j in cur["batches"]):
            lines.append("  every batch is done: the reds go to a tests-repair task"
                         + (f"; refused: {cur['task_error']}" if cur.get("task_error") else ""))
        else:
            retry = min((j["retry"] for j in jobs(cur) if not j["done"] and j["retry"]), default=None)
            lines.append(f"  waiting: the next try at {retry}" if retry else "  waiting: the next request is not asked")
        stuck = [b["job"] for b in v["blocked"]]
        for j in jobs(cur):
            if not j["done"] and j["errors"]:
                name = name_of(cur, j)
                lines.append(f"  {'the listing' if name == 'list' else 'batch ' + name[1:]} "
                             f"{'blocked' if name in stuck else 'failed'} after {j['attempt']} tries, "
                             + ("given up once its request is read" if j.get("give_up")
                                else f"next at {j['retry']}" if j["retry"] else "asked again")
                             + f": {j['errors'][-1]}")
        if stuck:
            lines.append("  `tests-repair sweep --give-up` gives the blocked ones up (their tests unresolved)")
    elif v["on"] and v.get("next"):
        lines.append(f"no sweep running: the next one starts at {v['next']['at']} ({v['next']['why']})")
    elif v["on"]:
        lines.append("no sweep running: the next one starts at the service's next round")
    if v.get("held"):
        lines.append(held_text(v["held"]))
    if last:
        task = last.get("task")
        made = f"task #{task} ({last.get('task_state') or 'its status not read'})" if task else (
            "queued for repair" if last.get("reds") else "no task")
        what = f"its listing given up ({last['gave_up']})" if last.get("gave_up") else counts(last)
        lines.append(f"last sweep #{last['id']} at {last['commit'][:10]}, ended {last['ended']}: {what}: {made}")
    elif not cur:
        lines.append("no sweep yet")
    return "\n".join(lines)
