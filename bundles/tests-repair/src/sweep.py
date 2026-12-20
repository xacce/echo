"""The test sweep: tests-repair's runner service (runner:services `sweep`, the command `tests-repair serve`) runs the
stalest tests of the clone at the dev branch's head and hands their reds to a tests-repair chain. `tests-repair
sweep` prints it.

While the project setting `sweep` is off the service does nothing. On, it runs one sweep after another:
- start: the dev branch's head as a commit SHA, pinned for the whole sweep;
- listing, at that commit: a slot tagged ARC is borrowed at the SHA for the moment of `tests list --json` there (on
  the set the runs use; the clone's journal is shared by every worktree), then given back. So the tests are the
  commit's own (a test new on dev is seen, a deleted one is not, the perma red marks are the commit's), never the main
  checkout's. Taken: the `sweep_size` tests with the oldest last run (`last.at`, any commit; never run is the oldest;
  ties by id), never a perma red one (`tests list` leaves them out) nor one already in hand: given to a work task still
  going (`repair_tests`) or to a tests-repair task not finished (its `tests`), so a red waiting for its repair is not
  swept and handed over again;
- batches, planned then: the tests stalest first in their groups (a group's tests always in one batch), each batch
  about BATCH seconds (the tests' median, else their last time, else their speed's limit, plus each group's
  preparation once; a group longer than that is a batch of its own). A batch's budget (repair.budget_of): its tests'
  too-slow bounds (the tests unit's rule), its groups' preparation once and a margin: only a genuine hang times out;
- one batch in flight: an explicit background ARC request at the sweep's commit (`arc request --explicit
  --background --budget B --key K`). ARC starts it only when no task's request waits and runs it in one slot, so task
  requests always go first and the sweep uses ARC's slots when they have time; a sweep may take hours;
- a finished request: the outcomes that say something (passed, failed, too-slow, timeout, skipped, missing) are
  kept. A request that ended in an error, has no explicit report proof, or left tests without an outcome (incomplete:
  never started; unknown) is tried again for those tests only, after a backoff, TRIES times in all; then they are
  `unrun` (said with the error, in the sweep and in the last sweep: never counted as ran) and the sweep goes on;
- end, when every batch is done: the reds (failed, too-slow, timeout; missing, skipped and unrun are not) go to one
  tests-repair task, fields `tests` (the reds), `commit` (the sweep's), `work_model_tag` high, released at once: the
  runner takes it, and it runs the reds again at the dev branch's head before it plans anything. No red: no task. Then
  the next sweep, at the dev branch's head then; a sweep that got no outcome at all waits IDLE seconds first.

State: the clone's store tests-repair:sweep, sweep.json {next (the next sweep's number), current, last (the last
finished sweep)}; a sweep {id, token, commit, started, ended, tests (None while not listed), batches [{tests,
budget, attempt, request, retry, errors, done, ended}], results {ID: outcome}, unrun {ID: why}, reds, task,
task_state}. Each change is saved before the next step, and every effect outside is idempotent by a key, so a runner
stopped at any point (its `arc request` or `tasks add` process may outlive it) resumes the same sweep (same commit,
the batches left) and never makes a thing twice:
- a batch's request has the key TOKEN.bINDEX.aATTEMPT: asked again after a stop, ARC answers with the request made
  with it. A request read back must be the batch's (its key, commit, tests, explicit, background and budget), else
  the number is not ours any more (ARC lost the request and gave the number again) and the batch asks anew; a
  request ARC no longer has is asked anew too; a finished one is read, never run again;
- the repair task is `tasks add --key TOKEN`: one task a sweep, whatever stopped where. It is released while it is a
  draft; one that is no draft any more is left as it is, and the state says what was found (`task_state`: released,
  or the status found), never that a dropped draft was released;
- a slot borrowed for listing is held by the name `tests-repair-sweep`: one a stopped service left is given back
  before the next borrow.
serve holds the store's key `serve` while it runs: one sweep a clone, however many runners serve it (another one says
so and ends; its runner starts it again a minute later)."""
import contextlib
import io
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from echo import api as echo_api
from echo_ext.slots import slots as slots_
from echo_ext.tasks.store import RUN_ENV, SCOPE_ENV

from . import repair

STORE = "sweep"  # unit.json data: the clone's
FILE = "sweep.json"
SERVE = "serve"  # the store's key the running service holds
SIZE = 300  # the setting sweep_size's default
POLL = 30.0  # seconds: the batch's request is not done yet, or a round failed
IDLE = 600.0  # seconds: nothing to sweep, or the last sweep got no outcome
OFF = 3600.0  # seconds: the setting sweep is off
BATCH = 180.0  # seconds of the tests' measured time a batch holds (whole groups; at least one)
TRIES = 3  # requests a batch's tests get before the ones still without an outcome are unrun
BACKOFF = 60.0  # seconds before a batch's second request; doubled for each one after
SLOT_TAG = "ARC"  # the slots the listing borrows: ARC's, as the runs
HOLDER = "tests-repair-sweep"  # the name a listing's slot is borrowed under
MODEL_TAG = "high"  # the repair chain's work tasks
TITLE = "Repair the red tests of test sweep #{}"
SAYS = ("passed", "failed", "too-slow", "timeout", "skipped", "missing")  # outcomes a request's report settles


class SweepError(echo_api.EchoError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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


def pending(sweep: dict) -> dict | None:
    """The batch in flight: the first one not done."""
    return next((b for b in sweep.get("batches") or [] if not b["done"]), None)


# --- a new sweep: the tests at its commit ---

def start(api, state: dict) -> dict:
    """A new sweep at the dev branch's head, its commit pinned and saved as the current one; not listed yet."""
    n = int(state.get("next") or 1)
    sweep = {"id": n, "token": f"sweep-{n}-{os.urandom(8).hex()}", "commit": repair.dev_commit(), "started": now(),
             "ended": None, "tests": None, "batches": [], "results": {}, "unrun": {}, "reds": None, "task": None,
             "task_state": None}
    state.update(current=sweep, next=n + 1)
    write(api, state)
    return sweep


def free_left(api, s) -> None:
    """Give back the slots a stopped service's listing left borrowed (held by HOLDER)."""
    for n in s.tag_slots.get(SLOT_TAG, []):
        try:
            h = s.holder(n)
        except echo_api.EchoError:
            continue  # unreadable: never release what cannot be verified
        if h and h.get("task") == HOLDER:
            with contextlib.redirect_stdout(io.StringIO()):
                slots_.release(s, n, force=True, expected=h.get("id"))


def borrow(api, commit: str) -> tuple[Path, str]:
    """A free slot tagged ARC at COMMIT, detached, held by HOLDER: (its path, the reservation)."""
    s = slots_.Slots(api)
    free_left(api, s)
    with contextlib.redirect_stdout(io.StringIO()):
        return slots_.borrow_reserved(s, HOLDER, commit, SLOT_TAG)


def give_back(api, path: Path, reservation: str) -> None:
    with contextlib.redirect_stdout(io.StringIO()):
        slots_.release(slots_.Slots(api), int(path.name), force=True, expected=reservation)


def list_at(api, root: Path) -> list[dict]:
    """`tests list --json` of the worktree ROOT on this set (every speed: the sweep's selection is its own)."""
    env = {k: v for k, v in api.env().items() if k not in (SCOPE_ENV, RUN_ENV)}
    r = api.run("tests", "list", ["--json"], build=str(api.set.path), root=root, env={**env, "ECHO_TESTS_NOT": ""},
                capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        if r.returncode:
            raise ValueError
        rows = json.loads(r.stdout)
    except ValueError:
        raise SweepError("`tests list --json` failed: " + (r.stdout + r.stderr).strip()[-3000:]) from None
    return [x for x in rows or [] if isinstance(x, dict) and repair.valid_id(x.get("id"))]


def listed(api, commit: str) -> list[dict]:
    """The tests at COMMIT, listed in a slot borrowed for the moment."""
    path, reservation = borrow(api, commit)
    try:
        return list_at(api, path)
    finally:
        give_back(api, path, reservation)


def in_hand() -> set[str]:
    """The tests given to a work task still going or to a tests-repair task not finished: their repair is under way."""
    held = repair.taken()
    for t in repair.flow.tasks("list", "--type", repair.TYPE) or []:
        if t["status"] not in repair.flow.GONE:
            held |= {i for i in (t["fields"].get("tests") or []) if isinstance(i, str)}
    return held


def last_at(row: dict) -> str:
    """When the test last ran (the journal's local time, which sorts as text); "" when it never ran: the oldest."""
    last = row.get("last")
    at = last.get("at") if isinstance(last, dict) else None
    return at if isinstance(at, str) else ""


def stalest(rows: list[dict], size: int, held: set[str]) -> list[dict]:
    """The SIZE rows with the oldest last run, oldest first, none of HELD."""
    rows = sorted((r for r in rows if r["id"] not in held), key=lambda r: (last_at(r), r["id"]))
    return rows[:size]


def cost(row: dict, limits: dict) -> float:
    """The test's measured time: its median, else its last time, else its speed's limit (a new test: very-slow's)."""
    last = row.get("last") if isinstance(row.get("last"), dict) else {}
    for v in (row.get("median"), last.get("seconds")):
        if repair.seconds(v) is not None:
            return repair.seconds(v)
    return repair.as_test(row).limit(limits)


def plan(rows: list[dict], limits: dict) -> list[dict]:
    """The batches of ROWS (stalest first): whole groups in the order of their stalest test, about BATCH seconds each
    with the groups' preparation; a batch's budget is repair.budget_of its tests."""
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(r.get("group") or r["id"], []).append(r)
    parts, part, spent = [], [], 0.0
    for g in groups.values():
        c = sum(cost(r, limits) for r in g) + repair.setups(g)
        if part and spent + c > BATCH:
            parts.append(part)
            part, spent = [], 0.0
        part += g
        spent += c
    if part:
        parts.append(part)
    return [{"tests": [r["id"] for r in p], "budget": repair.budget_of(p, limits), "attempt": 0, "request": None,
             "retry": None, "errors": [], "done": False, "ended": None} for p in parts]


def take(api, state: dict, sweep: dict) -> bool:
    """The sweep's tests and batches, from the listing at its commit; False when there is no test to take (the
    sweep is dropped, its number not spent)."""
    rows = stalest(listed(api, sweep["commit"]), int(api.settings.get("sweep_size", SIZE)), in_hand())
    if not rows:
        state.update(current=None, next=sweep["id"])
        write(api, state)
        return False
    sweep["tests"] = [r["id"] for r in rows]
    sweep["batches"] = plan(rows, repair.limits())
    write(api, state)
    return True


# --- the batch in flight ---

def key_of(sweep: dict, batch: dict) -> str:
    return f"{sweep['token']}.b{sweep['batches'].index(batch)}.a{batch['attempt']}"


def outstanding(sweep: dict, batch: dict) -> list[str]:
    """The batch's tests with no outcome yet that are not unrun."""
    return [t for t in batch["tests"] if t not in sweep["results"] and t not in sweep["unrun"]]


def ask(sweep: dict, batch: dict) -> int:
    """The batch's explicit background ARC request for its tests left, at the sweep's commit, under its key: the
    request made with the key if there is one (a retry after a stop), else a new one; its number."""
    with repair.ids_file(outstanding(sweep, batch)) as path:
        req = repair.read_json("arc", "request", "--commit", sweep["commit"], "--ids-file", path, "--explicit",
                               "--background", "--budget", str(float(batch["budget"])), "--key", key_of(sweep, batch),
                               "--json", label="arc request")
    return int(req["id"])


def request_of(n: int) -> dict | None:
    """ARC's request N (`arc show`); None when ARC has no such request."""
    r = repair.flow.echo("arc", "show", str(n), check=False)
    if r.returncode:
        if "no such request" in r.stdout + r.stderr:
            return None
        raise SweepError(f"`arc show {n}` failed: " + (r.stdout + r.stderr).strip()[-repair.flow.TAIL:])
    try:
        return json.loads(r.stdout)
    except ValueError:
        raise SweepError(f"`arc show {n}` gave no JSON: {r.stdout.strip()[-repair.flow.TAIL:]}") from None


def ours(sweep: dict, batch: dict, req: dict) -> bool:
    """REQ is the batch's request: its key, and so its commit, tests and mode."""
    if req.get("key") != key_of(sweep, batch):
        return False  # ARC lost ours and gave its number to another request
    want = {"commit": sweep["commit"], "tests": outstanding(sweep, batch), "explicit": True, "background": True,
            "budget": float(batch["budget"])}
    differs = [k for k, v in want.items() if req.get(k) != v]
    if differs:
        raise SweepError(f"ARC request {req['id']} has the key {req['key']} but another {', '.join(differs)}")
    return True


def failure(req: dict, left: list[str]) -> str | None:
    """Why the finished request REQ settled not every one of the tests LEFT; None when it did."""
    if req.get("error"):
        return str(req["error"])
    if int(req.get("report_version") or 0) < repair.REPORT_VERSION:
        return f"ARC request {req['id']} carries no explicit report proof (run by an older ARC service?)"
    got = req.get("results") or {}
    unsettled = [t for t in left if got.get(t) not in SAYS]
    if not unsettled:
        return None
    kinds = sorted({str(got.get(t) or "no outcome") for t in unsettled})
    return f"ARC request {req['id']}: {len(unsettled)} test(s) without an outcome ({', '.join(kinds)})"


def advance(api, state: dict, sweep: dict) -> float | None:
    """One step of the batch in flight: the seconds to wait before the next one; None when every batch is done."""
    batch = pending(sweep)
    if batch is None:
        return None
    due = stamp(batch["retry"])
    if due is not None and due > datetime.now(timezone.utc):
        return min(POLL, (due - datetime.now(timezone.utc)).total_seconds())
    if batch["request"] is None:
        batch["request"] = ask(sweep, batch)
        batch["retry"] = None
        write(api, state)
    req = request_of(batch["request"])
    if req is None or not ours(sweep, batch, req):  # gone, or the number is another's now: ask anew, same key
        batch["request"] = None
        write(api, state)
        return 0.0
    if req.get("state") != "done":
        return POLL
    left = outstanding(sweep, batch)
    why = failure(req, left)
    if not req.get("error") and int(req.get("report_version") or 0) >= repair.REPORT_VERSION:
        got = req.get("results") or {}
        sweep["results"].update({t: got[t] for t in left if got.get(t) in SAYS})
    if why is None:
        batch.update(done=True, ended=now())
    else:
        batch["errors"] = (batch["errors"] + [why])[-TRIES:]
        batch["attempt"] += 1
        batch["request"] = None
        if batch["attempt"] >= TRIES:
            sweep["unrun"].update({t: why for t in outstanding(sweep, batch)})
            batch.update(done=True, ended=now())
        else:
            wait = BACKOFF * 2 ** (batch["attempt"] - 1)
            batch["retry"] = (datetime.now(timezone.utc) + timedelta(seconds=wait)).isoformat(timespec="seconds")
    write(api, state)
    return 0.0


# --- the end of a sweep ---

def reds(sweep: dict) -> list[str]:
    """The tests the sweep saw red (failed, too-slow, timeout); no outcome is no red."""
    return [t for t in sweep["tests"] or [] if sweep["results"].get(t) in repair.RED]


def make_task(sweep: dict, red: list[str]) -> int:
    """The sweep's tests-repair task, made once by its token (`tasks add --key`): its id."""
    body = (f"Test sweep #{sweep['id']} ran {len(sweep['tests'])} test(s) through ARC at {sweep['commit'][:10]} (the "
            f"dev branch's head then); {len(red)} of them were red there. This task runs them again at the dev "
            "branch's head now: the ones that pass are recorded flaky, the rest are repaired by its chain.")
    with repair.text_file(json.dumps(red)) as path:
        made = repair.flow.tasks("add", TITLE.format(sweep["id"]), "--type", repair.TYPE, "--key", sweep["token"],
                                 "--field-file", f"tests={path}", "--field", f"commit={json.dumps(sweep['commit'])}",
                                 "--field", f"work_model_tag={json.dumps(MODEL_TAG)}", "--body", body)
    return int(made["id"])


def release(tid: int) -> str:
    """Release the task while it is a draft: "released"; one no draft any more is left: the status found."""
    status = (repair.flow.tasks("show", str(tid)) or {}).get("status")
    if status != "draft":
        return str(status)
    repair.flow.tasks("release", str(tid))
    return "released"


def hand_over(api, state: dict, sweep: dict) -> None:
    """Every batch is done: the reds to one released tests-repair task, then the sweep is the last one and there is
    no current."""
    red = reds(sweep)
    sweep["reds"] = red
    if red:
        if sweep["task"] is None:
            sweep["task"] = make_task(sweep, red)
            write(api, state)
        if sweep["task_state"] is None:
            sweep["task_state"] = release(sweep["task"])
            write(api, state)
    sweep["ended"] = now()
    state.update(last=sweep, current=None)
    write(api, state)


# --- the service ---

def round_(api) -> float:
    """One step of the sweep (the caller holds `serve`): the seconds to wait before the next."""
    state = read(api)
    sweep = state.get("current") or start(api, state)
    if sweep["tests"] is None and not take(api, state, sweep):
        return IDLE
    wait = advance(api, state, sweep)
    if wait is not None:
        return wait
    hand_over(api, state, sweep)
    return 0.0 if sweep["results"] else IDLE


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
                if wait:
                    time.sleep(wait)
    except echo_api.Busy:
        print("tests-repair sweep: another one runs in this clone", flush=True)
        return 1


# --- what it says ---

def view(api) -> dict:
    """The current sweep and the last one, as `sweep --json` prints them: {on, current, waiting, last}; `waiting` is
    the batch in flight's ARC request ({id, state, waits}) or None."""
    state = read(api)
    cur, waiting = state.get("current"), None
    batch = pending(cur) if cur else None
    if batch and batch["request"] is not None:
        req = request_of(batch["request"]) or {}
        waiting = {"id": batch["request"], "state": req.get("state", "gone"), "waits": req.get("waits")}
    return {"on": bool(api.settings.get("sweep")), "current": cur, "waiting": waiting, "last": state.get("last")}


def counts(sweep: dict) -> str:
    """ran/total, reds and unrun of a sweep, as both summaries say it."""
    red, unrun = reds(sweep), sweep.get("unrun") or {}
    text = (f"{len(sweep['results'])}/{len(sweep['tests'] or [])} tests ran, {len(red)} red"
            + (f" ({', '.join(red)})" if red else ""))
    if unrun:
        text += f", {len(unrun)} unrun ({next(iter(unrun.values()))})"
    return text


def text(v: dict) -> str:
    lines = [] if v["on"] else ["the sweep is off (tests-repair setting sweep)"]
    cur, last = v["current"], v["last"]
    if cur and cur["tests"] is None:
        lines.append(f"sweep #{cur['id']} at {cur['commit'][:10]} since {cur['started']}: listing its tests")
    elif cur:
        lines.append(f"sweep #{cur['id']} at {cur['commit'][:10]} since {cur['started']}: {counts(cur)} so far")
        batch, w = pending(cur), v["waiting"]
        if w:
            lines.append(f"  waiting: ARC request {w['id']} {w['state']}" + (f": {w['waits']}" if w["waits"] else ""))
        elif batch and batch["retry"]:
            lines.append(f"  waiting: the batch is asked again at {batch['retry']}")
        elif batch:
            lines.append("  waiting: the next batch is not asked yet")
        else:
            lines.append("  every batch is done: the reds go to a tests-repair task")
        if batch and batch["errors"]:
            lines.append(f"  the batch's try {batch['attempt']} of {TRIES} failed: {batch['errors'][-1]}")
    elif v["on"]:
        lines.append("no sweep running: the next one starts at the service's next round")
    if last:
        task = last.get("task")
        made = (f"task #{task} " + ("released" if last.get("task_state") == "released"
                                    else f"not released (found {last.get('task_state') or 'not yet read'})")
                if task else "no task")
        lines.append(f"last sweep #{last['id']} at {last['commit'][:10]}, ended {last['ended']}: {counts(last)}: "
                     f"{made}")
    elif not cur:
        lines.append("no sweep yet")
    return "\n".join(lines)
