"""The test sweep: tests-repair's runner service (runner:services `sweep`, the command `tests-repair serve`) runs the
stalest tests of the clone at the dev branch's head and hands their reds to a tests-repair chain. `tests-repair
sweep` prints it.

While the project setting `sweep` is off the service does nothing. On, it runs one sweep after another:
- start: the dev branch's head as a commit SHA, and the `sweep_size` tests with the oldest last run in the tests
  journal (`tests list --json`: `last.at`, any commit; a test never run is the oldest; ties by id), never a perma red
  one (`tests list` leaves them out) nor one a work task still going was given (`repair_tests`);
- batches, planned at the start: the tests stalest first in their groups (a group's tests always in one batch), each
  batch about BATCH seconds of their measured time (the median, else the last time, else the limit of their speed; a
  group longer than that is a batch of its own). A batch's budget is the sum of its tests' too-slow bounds (the tests
  unit's own rule) plus MARGIN: only a run past every test's own bound is killed, so a timeout is a real one;
- one batch in flight: an explicit background ARC request at the sweep's commit (`arc request --explicit
  --background --budget`). ARC starts it only when no task's request waits and runs it in one slot, so task requests
  always go first and the sweep uses ARC's slots when they have time; a sweep may take hours;
- a finished request: its outcomes are the batch's; a request that ended in an error gives the batch none (said in
  the batch) and the sweep goes on. A test without an outcome is no red and, its last run unchanged, leads the next
  sweep;
- end, when every batch ran: the reds (failed, too-slow, timeout; missing, skipped, incomplete, unknown and no
  outcome are not) go to one tests-repair task, fields `tests` (the reds), `commit` (the sweep's), `work_model_tag`
  high and `sweep` (the sweep's token), released at once: the runner takes it, and it runs the reds again at the dev
  branch's head before it plans anything. No red: no task. Then the next sweep, at the dev branch's head then; a sweep
  that got no outcome at all (every request failed) waits IDLE seconds first.

State: the clone's store tests-repair:sweep, sweep.json {next (the next sweep's number), current, last (the last
finished sweep)}; a sweep {id, commit, started, ended, tests (stalest first), batches [{tests, budget, asked,
request, done, ended, error}], results {ID: outcome}, reds, token, task, released}. Each change is saved before the
next effect and every effect is preceded by its intent, so a runner stopped at any point resumes the same sweep (same
commit, the batches left):
- a batch's request: `asked` (the time) is saved before `arc request`, the request's number right after it. A batch
  asked without a number (stopped in between) takes the background request ARC holds for the sweep's commit and the
  batch's tests made since `asked`, or asks again when there is none; a request that finished meanwhile is read, never
  run again; a request ARC no longer has is asked again;
- the repair task: the token is saved before `tasks add` and carried by the task (its field `sweep`), its id right
  after, `released` after `tasks release`; a sweep stopped in between finds its task by the token: exactly one task a
  sweep. A task that is no draft any more (released or dropped by a person) is not released again.
serve holds the store's key `serve` while it runs: one sweep a clone, however many runners serve it (another one says
so and ends; its runner starts it again a minute later)."""
import json
import os
import time
from datetime import datetime, timezone

from echo import api as echo_api
from echo_ext.tests import engine as tests_engine

from . import repair

STORE = "sweep"  # unit.json data: the clone's
FILE = "sweep.json"
SERVE = "serve"  # the store's key the running service holds
SIZE = 300  # the setting sweep_size's default
POLL = 30.0  # seconds: the batch's request is not done yet, or a round failed
IDLE = 600.0  # seconds: nothing to sweep, or the last sweep got no outcome
OFF = 3600.0  # seconds: the setting sweep is off
BATCH = 180.0  # seconds of the tests' measured time a batch holds (whole groups; at least one)
MARGIN = 60.0  # seconds a batch's budget has beyond its tests' bounds: the adapters' start and discovery
MODEL_TAG = "high"  # the repair chain's work tasks
FIELD = "sweep"  # the repair task's field: the token of the sweep that made it
TITLE = "Repair the red tests of test sweep #{}"


class SweepError(echo_api.EchoError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def flow():
    """matt-flow's flow, as repair binds it."""
    return repair.flow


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


# --- a new sweep ---

def last_at(row: dict) -> str:
    """When the test last ran (the journal's local time, which sorts as text); "" when it never ran: the oldest."""
    last = row.get("last")
    at = last.get("at") if isinstance(last, dict) else None
    return at if isinstance(at, str) else ""


def stalest(size: int) -> list[dict]:
    """`tests list --json` rows of the SIZE tests with the oldest last run, oldest first; perma red ones are not
    listed, the ones a work task still going was given are left out."""
    rows = repair.read_json("tests", "list", "--json", label="tests list --json",
                            env={"ECHO_TESTS_NOT": ""})  # every speed: the sweep's selection is its own
    busy = repair.taken()
    rows = [r for r in rows or [] if isinstance(r, dict) and repair.valid_id(r.get("id")) and r["id"] not in busy]
    rows.sort(key=lambda r: (last_at(r), r["id"]))
    return rows[:size]


def as_test(row: dict) -> tests_engine.Test:
    """The row as the tests unit's Test, for its limits."""
    speed = row.get("speed") if row.get("speed") in tests_engine.SPEED else None
    return tests_engine.Test(row["id"], row["id"].split(":", 1)[0], row.get("file") or "", frozenset(),
                             speed=tests_engine.Speed(speed))


def number(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None


def cost(row: dict, limits: dict) -> float:
    """The test's measured time: its median, else its last time, else its speed's limit (a new test: very-slow's)."""
    last = row.get("last") if isinstance(row.get("last"), dict) else {}
    for v in (row.get("median"), last.get("seconds")):
        if number(v) is not None:
            return number(v)
    return as_test(row).limit(limits)


def plan(rows: list[dict], limits: dict) -> list[dict]:
    """The batches of ROWS (stalest first): whole groups in the order of their stalest test, about BATCH seconds
    each; a batch's budget is its tests' too-slow bounds plus MARGIN."""
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(r.get("group") or r["id"], []).append(r)
    parts, part, spent = [], [], 0.0
    for g in groups.values():
        c = sum(cost(r, limits) for r in g)
        if part and spent + c > BATCH:
            parts.append(part)
            part, spent = [], 0.0
        part += g
        spent += c
    if part:
        parts.append(part)
    return [{"tests": [r["id"] for r in p], "budget": round(sum(as_test(r).allowed(limits) for r in p) + MARGIN, 1),
             "asked": None, "request": None, "done": False, "ended": None, "error": None} for p in parts]


def start(api, state: dict) -> dict | None:
    """A new sweep at the dev branch's head, saved as the current one; None when there is no test to take."""
    commit = repair.dev_commit()
    rows = stalest(int(api.settings.get("sweep_size", SIZE)))
    if not rows:
        return None
    limits = tests_engine.limits_of(api.of("tests").settings)
    sweep = {"id": int(state.get("next") or 1), "commit": commit, "started": now(), "ended": None,
             "tests": [r["id"] for r in rows], "batches": plan(rows, limits), "results": {}, "reds": None,
             "token": None, "task": None, "released": False}
    state.update(current=sweep, next=sweep["id"] + 1)
    write(api, state)
    return sweep


# --- the batch in flight ---

def ask(sweep: dict, batch: dict) -> int:
    """The batch's explicit background ARC request at the sweep's commit; its number."""
    with repair.ids_file(batch["tests"]) as path:
        req = repair.read_json("arc", "request", "--commit", sweep["commit"], "--ids-file", path, "--explicit",
                               "--background", "--budget", f"{batch['budget']:g}", "--json", label="arc request")
    return int(req["id"])


def stamp(text) -> datetime | None:
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def adopt(sweep: dict, batch: dict) -> int | None:
    """The request a stopped sweep asked for the batch without saving its number: ARC's background request for the
    sweep's commit and exactly the batch's tests, made since the batch was asked (the oldest such)."""
    since = stamp(batch["asked"])
    if since is None:
        return None
    mine = []
    for r in repair.read_json("arc", "list", "--json", label="arc list --json") or []:
        made = stamp(r.get("made")) if isinstance(r, dict) else None
        if made is not None and made >= since and r.get("background") and r.get("commit") == sweep["commit"] \
                and r.get("tests") == batch["tests"] and isinstance(r.get("id"), int):
            mine.append(r["id"])
    return min(mine, default=None)


def request_of(n: int) -> dict | None:
    """ARC's request N (`arc show`); None when ARC has no such request."""
    r = flow().echo("arc", "show", str(n), check=False)
    if r.returncode:
        if "no such request" in r.stdout + r.stderr:
            return None
        raise SweepError(f"`arc show {n}` failed: " + (r.stdout + r.stderr).strip()[-flow().TAIL:])
    try:
        return json.loads(r.stdout)
    except ValueError:
        raise SweepError(f"`arc show {n}` gave no JSON: {r.stdout.strip()[-flow().TAIL:]}") from None


def advance(api, state: dict, sweep: dict) -> float | None:
    """One step of the batch in flight: the seconds to wait before the next one; None when every batch ran."""
    batch = next((b for b in sweep["batches"] if not b["done"]), None)
    if batch is None:
        return None
    if batch["request"] is None:
        n = adopt(sweep, batch) if batch["asked"] else None
        if n is None:
            batch["asked"] = now()
            write(api, state)  # the intent first: a stop before the number is saved adopts the request
            n = ask(sweep, batch)
        batch["request"] = n
        write(api, state)
    req = request_of(batch["request"])
    if req is None:  # ARC lost it: it never ran as far as anyone knows
        batch.update(request=None, asked=None)
        write(api, state)
        return 0.0
    if req.get("state") != "done":
        return POLL
    if req.get("error"):
        batch["error"] = str(req["error"])
    else:
        got = req.get("results") or {}
        sweep["results"].update({t: got[t] for t in batch["tests"] if isinstance(got.get(t), str)})
    batch.update(done=True, ended=now())
    write(api, state)
    return 0.0


# --- the end of a sweep ---

def reds(sweep: dict) -> list[str]:
    """The tests the sweep saw red (failed, too-slow, timeout); no outcome is no red."""
    return [t for t in sweep["tests"] if sweep["results"].get(t) in repair.RED]


def made_by(token: str) -> int | None:
    """The tests-repair task that carries the sweep's token (any status)."""
    for t in flow().tasks("list", "--type", repair.TYPE) or []:
        if (t.get("fields") or {}).get(FIELD) == token:
            return int(t["id"])
    return None


def make_task(sweep: dict, red: list[str]) -> int:
    body = (f"Test sweep #{sweep['id']} ran {len(sweep['tests'])} test(s) through ARC at {sweep['commit'][:10]} (the "
            f"dev branch's head then); {len(red)} of them were red there. This task runs them again at the dev "
            "branch's head now: the ones that pass are recorded flaky, the rest are repaired by its chain.")
    with repair.text_file(json.dumps(red)) as path:
        made = flow().tasks("add", TITLE.format(sweep["id"]), "--type", repair.TYPE, "--field-file", f"tests={path}",
                            "--field", f"commit={json.dumps(sweep['commit'])}",
                            "--field", f"work_model_tag={json.dumps(MODEL_TAG)}",
                            "--field", f"{FIELD}={json.dumps(sweep['token'])}", "--body", body)
    return int(made["id"])


def release(tid: int) -> None:
    """Release the task while it is a draft; one no draft any more was released (or dropped by a person)."""
    task = flow().tasks("show", str(tid))
    if (task or {}).get("status") == "draft":
        flow().tasks("release", str(tid))


def hand_over(api, state: dict, sweep: dict) -> None:
    """Every batch ran: the reds to one released tests-repair task (exactly one, across a stop anywhere), then the
    sweep is the last one and there is no current."""
    red = reds(sweep)
    sweep["reds"] = red
    if red:
        if sweep["task"] is None:
            found = made_by(sweep["token"]) if sweep["token"] else None
            if found is None:
                if not sweep["token"]:
                    sweep["token"] = f"sweep-{sweep['id']}-{os.urandom(8).hex()}"
                    write(api, state)  # the intent first: a stop before the id is saved finds the task by it
                found = make_task(sweep, red)
            sweep["task"] = found
            write(api, state)
        if not sweep["released"]:
            release(sweep["task"])
            sweep["released"] = True
            write(api, state)
    sweep["ended"] = now()
    state.update(last=sweep, current=None)
    write(api, state)


# --- the service ---

def round_(api) -> float:
    """One step of the sweep (the caller holds `serve`): the seconds to wait before the next."""
    state = read(api)
    sweep = state.get("current")
    if sweep is None:
        sweep = start(api, state)
        if sweep is None:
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
                except (echo_api.EchoError, flow().FlowError, OSError) as e:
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
    if cur:
        batch = next((b for b in cur["batches"] if not b["done"]), None)
        if batch and batch["request"] is not None:
            req = request_of(batch["request"]) or {}
            waiting = {"id": batch["request"], "state": req.get("state", "gone"), "waits": req.get("waits")}
    return {"on": bool(api.settings.get("sweep")), "current": cur, "waiting": waiting, "last": state.get("last")}


def text(v: dict) -> str:
    lines = [] if v["on"] else ["the sweep is off (tests-repair setting sweep)"]
    cur, last = v["current"], v["last"]
    if cur:
        ran = sum(len(b["tests"]) for b in cur["batches"] if b["done"])
        red = reds(cur)
        lines.append(f"sweep #{cur['id']} at {cur['commit'][:10]} since {cur['started']}: {ran}/{len(cur['tests'])} "
                     f"tests ran, {len(red)} red so far" + (f" ({', '.join(red)})" if red else ""))
        w = v["waiting"]
        if w:
            lines.append(f"  waiting: ARC request {w['id']} {w['state']}" + (f": {w['waits']}" if w["waits"] else ""))
        elif any(not b["done"] for b in cur["batches"]):
            lines.append("  waiting: the next batch is not asked yet")
        else:
            lines.append("  every batch ran: the reds go to a tests-repair task")
        errors = [b for b in cur["batches"] if b["error"]]
        if errors:
            lines.append(f"  {len(errors)} batch(es) got no outcome: {errors[-1]['error']}")
    elif v["on"]:
        lines.append("no sweep running: the next one starts at the service's next round")
    if last:
        red = last.get("reds") or []
        made = (f"task #{last['task']}" + ("" if last.get("released") else " (not released)")) if last.get("task") \
            else "no task"
        lines.append(f"last sweep #{last['id']} at {last['commit'][:10]}, ended {last['ended']}: "
                     f"{len(last['tests'])} tests, {len(red)} red: {made}")
    elif not cur:
        lines.append("no sweep yet")
    return "\n".join(lines)
