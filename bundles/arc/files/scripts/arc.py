"""ARC (auto revert check): runs given tests at a given commit on the slots tagged ARC and says, per
test, whether it passed. It knows nothing of who asks or why. Run through `python _echo/echo.py run arc ...`.

  request --commit C --id ID [--id ID ...] [--json]   queue a run; prints its number
  show N [--json]                                    a request: state, slot, results
  list [--json]                                      the requests, newest first
  serve                                              the ARC system: queued requests go onto free ARC slots and
                                                     run there; the runner keeps it running (services.d)
  tick                                               one round of serve

Requests live in <git-common-dir>/echo-arc/N.json (every worktree sees them): {id, commit, tests, state (queued,
running, done), made, tries, slot, path, started, ended, results {ID: passed|failed|too-slow|timeout|missing}, error, waits, log}. A run: a
slot tagged ARC borrowed at the commit (`slots reserve --detach COMMIT --tag ARC`), `tests run --id ...` in it
with ECHO_SLOT_TAG=ARC (a run's parallel slots are ARC ones too); a test the run names on a `RESULT: ID` line
(failed, too-slow, timeout, missing) has that result, every other one passed; a run that fails naming none of them is
the request's error. The
run beats every 10 s: a running request whose beat is a minute old lost its run (the machine stopped): its slot is
freed and it is queued again, 3 times at most, then an error. No ARC slot made (`run slots tags ARC SLOTS`,
then `run slots init`): the requests wait, `waits` says why.

Task type `arc` (a plain task, no model): fields `tests` (ids), `commit`, `callback` (a list: a script under _echo and
its arguments) and `data` (anything; the callback gets it as it is). Its prepare queues the request (field `request`)
and asks the runner to wait while it is not done; then the task runs as a script: the callback gets JSON on stdin,
{task, request}, in the project's root; its output goes into the task's result; it passes: the task is done, fails:
blocked. A request's error blocks the task (the callback is not called); opened again, the task queues a new request.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
TAG = "ARC"
TYPE = "arc"
BEAT = 10  # seconds between a run's beats
LOST = 60  # seconds: a running request whose beat is older lost its run
TRIES = 3  # lost runs before the request is an error
POLL = 5  # seconds between serve's rounds
TAIL = 3000
BAD = re.compile(r"^(failed|too-slow|timeout|missing): (\S*:\S+)", re.M)  # tests.py's `RESULT: ID` lines
SCOPE = ("ECHO_TASK_SCOPE", "ECHO_TASK_RUN", "ECHO_ROOT")


class ArcError(Exception):
    pass


def root() -> Path:
    return Path(os.environ.get("ECHO_ROOT") or HERE.parent.parent)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean_env(**more: str) -> dict:
    """Another echo command's environment: no task scope (a script, not the agent), utf-8."""
    env = {k: v for k, v in os.environ.items() if k not in SCOPE}
    return {**env, "PYTHONIOENCODING": "utf-8", **more}


def git(*args: str, cwd: Path) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise ArcError(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def run_echo(*args: str, cwd: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(cwd / "_echo" / "echo.py"), "run", *args], cwd=cwd,
                          capture_output=True, text=True, encoding="utf-8", env=env or clean_env())


def tasks(*args: str):
    r = run_echo("tasks", *args, "--json", cwd=root())
    if r.returncode != 0:
        raise ArcError(f"tasks {' '.join(args[:2])}: {(r.stdout + r.stderr).strip()}")
    return json.loads(r.stdout) if r.stdout.strip() else None


# --- the queue ---

def queue() -> Path:
    return Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=root())) / "echo-arc"


def path(n: int) -> Path:
    return queue() / f"{n}.json"


def load(n: int) -> dict:
    p = path(n)
    if not p.exists():
        raise ArcError(f"no ARC request {n}")
    return json.loads(p.read_text(encoding="utf-8"))


def save(req: dict) -> None:
    p = path(req["id"])
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(req, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def requests() -> list[dict]:
    q = queue()
    found = [int(p.stem) for p in q.glob("*.json") if p.stem.isdigit()] if q.is_dir() else []
    return [load(n) for n in sorted(found)]


def request(commit: str, tests: list[str]) -> dict:
    ids = list(dict.fromkeys(t for t in tests if t))
    if not ids:
        raise ArcError("a request needs tests: --id ID")
    try:
        sha = git("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}", cwd=root())
    except ArcError:
        raise ArcError(f"no such commit: {commit}") from None
    q = queue()
    q.mkdir(parents=True, exist_ok=True)
    n = max([int(p.stem) for p in q.glob("*.json") if p.stem.isdigit()], default=0) + 1
    while True:  # another request may take the number first
        try:
            fd = os.open(path(n), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            break
        except FileExistsError:
            n += 1
    req = {"id": n, "commit": sha, "tests": ids, "state": "queued", "made": now(), "tries": 0}
    save(req)
    return req


def beat_file(n: int) -> Path:
    return queue() / f"{n}.beat"


def log_file(n: int) -> Path:
    return queue() / f"{n}.log"


# --- the system ---

def borrow(req: dict) -> tuple[int, Path] | str:
    """An ARC slot at the request's commit: (number, folder), else why none."""
    r = run_echo("slots", "reserve", f"arc-{req['id']}", "--detach", req["commit"], "--tag", TAG, cwd=root())
    got = re.search(r"^reserved slot (\d+)", r.stdout, re.M)
    where = next((l.split(":", 1)[1].strip() for l in r.stdout.splitlines() if l.startswith("work only in:")), "")
    if r.returncode != 0 or not got or not where:
        return (r.stderr or r.stdout).strip().removeprefix("slots: ") or "no slot"
    return int(got.group(1)), Path(where)


def free(req: dict) -> None:
    if req.get("slot"):
        run_echo("slots", "release", "--slot", str(req["slot"]), "--force", cwd=root())


def lost(req: dict) -> bool:
    b = beat_file(req["id"])
    seen = b.stat().st_mtime if b.exists() else 0.0
    return time.time() - seen > LOST


def tick() -> None:
    for req in requests():
        if req["state"] == "running" and lost(req):
            free(req)
            req["tries"] = req.get("tries", 0) + 1
            req.update(slot=None, path=None)
            if req["tries"] >= TRIES:
                req.update(state="done", ended=now(), error=f"the run was lost {req['tries']} times (no beat for "
                                                            f"{LOST}s)")
            else:
                req["state"] = "queued"
            save(req)
    for req in requests():
        if req["state"] != "queued":
            continue
        got = borrow(req)
        if isinstance(got, str):
            if req.get("waits") != got:
                req["waits"] = got
                save(req)
            return  # the oldest waits first: no slot for it, none for the later ones
        n, where = got
        beat_file(req["id"]).write_text("", encoding="utf-8")
        req.update(state="running", slot=n, path=str(where), started=now(), waits=None)
        save(req)
        start_run(req["id"])


def start_run(n: int) -> None:
    """`exec N` on its own: serve goes on while it runs, and it outlives serve."""
    flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "exec", str(n)], cwd=root(),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     env=clean_env(ECHO_ROOT=str(root())), **flags)


def execute(n: int) -> None:
    """One request's run, in its slot; started by tick, beats while the tests run."""
    req = load(n)
    stop = threading.Event()

    def beat():
        while not stop.wait(BEAT):
            beat_file(n).write_text("", encoding="utf-8")

    threading.Thread(target=beat, daemon=True).start()
    try:
        env = {k: v for k, v in clean_env(ECHO_SLOT_TAG=TAG).items() if k != "ECHO_TESTS_NOT"}
        r = run_echo("tests", "run", *(a for t in req["tests"] for a in ("--id", t)), cwd=Path(req["path"]), env=env)
        out = (r.stdout + r.stderr).strip()
        log_file(n).write_text(out, encoding="utf-8")
        bad = {test: result for result, test in BAD.findall(out)}
        if r.returncode and not set(bad) & set(req["tests"]):
            req.update(error=f"the tests run failed naming none of the tests (exit {r.returncode}): {out[-TAIL:]}")
        else:
            req["results"] = {t: bad.get(t, "passed") for t in req["tests"]}
    except (ArcError, OSError, ValueError) as e:
        req["error"] = f"the run stopped: {e}"
    finally:
        stop.set()
        free(req)
        req.update(state="done", ended=now(), slot=None, path=None, log=str(log_file(n)))
        save(req)


def serve() -> int:
    q = queue()
    q.mkdir(parents=True, exist_ok=True)
    lock = q / "serve.lock"
    if lock.exists() and time.time() - lock.stat().st_mtime < LOST:
        print(f"arc: another serve runs ({lock} beat {time.time() - lock.stat().st_mtime:.0f}s ago)", flush=True)
        return 1
    print(f"{now()} arc: serving", flush=True)
    try:
        while True:
            lock.write_text(str(os.getpid()), encoding="utf-8")
            try:
                tick()
            except (ArcError, OSError, ValueError) as e:
                print(f"{now()} arc: {e}", flush=True)
            time.sleep(POLL)
    except KeyboardInterrupt:
        return 0
    finally:
        lock.unlink(missing_ok=True)


# --- the task type ---

def queued_for(task: dict) -> dict:
    """The task's request, queued now when it has none."""
    f = task["fields"]
    if f.get("request"):
        req = load(int(f["request"]))
        if not req.get("error"):
            return req  # an error blocked the task: a person who opens it again asks anew
    tests, commit, callback = f.get("tests"), f.get("commit"), f.get("callback")
    if not isinstance(tests, list) or not tests or not isinstance(commit, str) or not commit \
            or not isinstance(callback, list) or not callback:
        raise ArcError("an arc task needs the fields tests (a list of ids), commit and callback (a list: a script "
                       "under _echo and its arguments)")
    req = request(commit, [str(t) for t in tests])
    tasks("field", str(task["id"]), "request", str(req["id"]))
    return req


def prepare(data: dict) -> dict:
    req = queued_for(data["task"])
    if req["state"] != "done":
        return {"wait": f"ARC request {req['id']} {req['state']}" + (f": {req['waits']}" if req.get("waits") else "")}
    return {"agent": "script", "model": str(Path(__file__).resolve()), "cwd": str(root()), "input": TYPE}


def summary(req: dict) -> str:
    res = req.get("results") or {}
    bad = [t for t, v in res.items() if v != "passed"]
    return (f"ARC request {req['id']} at {req['commit'][:10]}: {len(res) - len(bad)} passed, {len(bad)} failed"
            + (f" ({', '.join(bad)})" if bad else ""))


def finish_task(tid: int) -> None:
    task = tasks("show", str(tid))
    req = load(int(task["fields"]["request"]))
    if req.get("error"):
        raise ArcError(f"ARC request {req['id']}: {req['error']}")
    script, *args = task["fields"]["callback"]
    r = subprocess.run([sys.executable, str(root() / "_echo" / script), *map(str, args)], cwd=root(),
                       input=json.dumps({"task": task, "request": req}, ensure_ascii=False), capture_output=True,
                       text=True, encoding="utf-8", env=clean_env(ECHO_ROOT=str(root())))
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0:
        raise ArcError(f"{summary(req)}; the callback {script} failed: {out[-TAIL:]}")
    tasks("section", str(tid), "result", summary(req) + (f"\n{out[-TAIL:]}" if out else ""))
    tasks("move", str(tid), "done")


def run_as_agent() -> int:
    """The arc task in ECHO_TASK_SCOPE, its request done: the callback, then done (blocked on a failure)."""
    sys.stdin.read()  # the prompt: nothing to read in it
    tid = int(os.environ["ECHO_TASK_SCOPE"])
    try:
        finish_task(tid)
    except (ArcError, OSError, ValueError, KeyError) as e:
        tasks("move", str(tid), "blocked", "--reason", str(e)[-500:])
    return 0


# --- the commands ---

def line(req: dict) -> str:
    extra = summary(req) if req["state"] == "done" and not req.get("error") else \
        (f"error: {req['error'][:200]}" if req.get("error") else
         f"slot {req['slot']}" if req["state"] == "running" else req.get("waits") or "")
    return f"{req['id']}  {req['state']}  {req['commit'][:10]}  {len(req['tests'])} test(s)  {extra}".rstrip()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    if not argv:
        if os.environ.get("ECHO_TASK_SCOPE"):
            return run_as_agent()
        print(__doc__)
        return 2
    try:
        if argv[0] in ("prepare", "finish"):
            data = json.loads(sys.stdin.read())
            if argv[0] == "prepare":
                print(json.dumps(prepare(data)))
            return 0
        if argv[0] == "exec" and len(argv) == 2:
            execute(int(argv[1]))
            return 0
        p = argparse.ArgumentParser(prog="arc", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
        sub = p.add_subparsers(dest="cmd", required=True)
        s = sub.add_parser("request"); s.add_argument("--commit", required=True)
        s.add_argument("--id", action="append", default=[], dest="ids"); s.add_argument("--json", action="store_true")
        s = sub.add_parser("show"); s.add_argument("n", type=int); s.add_argument("--json", action="store_true")
        s = sub.add_parser("list"); s.add_argument("--json", action="store_true")
        sub.add_parser("serve")
        sub.add_parser("tick")
        args = p.parse_args(argv)
        if args.cmd == "request":
            req = request(args.commit, args.ids)
            print(json.dumps(req, indent=1) if args.json else f"ARC request {req['id']} queued: {len(req['tests'])} "
                                                               f"test(s) at {req['commit'][:10]}")
        elif args.cmd == "show":
            req = load(args.n)
            print(json.dumps(req, indent=1, ensure_ascii=False) if args.json else line(req))
        elif args.cmd == "list":
            reqs = list(reversed(requests()))
            print(json.dumps(reqs, indent=1, ensure_ascii=False) if args.json else
                  "\n".join(line(r) for r in reqs) or "no ARC requests")
        elif args.cmd == "serve":
            return serve()
        else:
            tick()
    except ArcError as e:
        print(f"arc: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
