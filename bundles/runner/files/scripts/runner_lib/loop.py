"""The runner's loop: one process watches every agent it started; all state lives in the tasks database."""
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import agents
from studio_lib.client import Beacon
from tasks_lib.hooks import move
from tasks_lib.store import POOL, SCOPE_ENV, Store, TaskError

from .db import RunnerDB, ago

DEFAULTS = {"agent": "claude", "model": "opus", "threads": 8, "poll_seconds": 5, "stuck_minutes": 30,
            "command_hours": 4, "log_days": 30, "unfinished_limit": 3, "wait_seconds": 30}
MESSAGES = {
    "restarted": "Your previous run stopped unfinished (the runner restarted). Look at what was done and continue "
                 "the task.",
    "stuck": "Nothing happened in your session for a long time ({why}). Continue the task.",
    "unfinished": "The task is still in work. Finish it and move it to done, or to blocked with the reason.",
    "repeat": "The task has new notes:\n\n{notes}\n\nContinue the task; move it to done again when it is done.",
}


@dataclass
class Active:
    rid: int
    task: int
    proc: subprocess.Popen
    out: object
    job: dict
    agents_left: list = field(default_factory=list)  # fallbacks not yet tried


def agent_chain(task: dict, chosen: dict, cfg: dict) -> list[dict]:
    """Preferred agent then fallbacks: [{"backend", "model", "effort"}]. Task fields `agent`, `model`, `effort`,
    `fallback` (a list of "backend", "backend:model" or {"agent", "model", "effort"}); `prepare` overrides the first."""
    f = task["fields"]
    first = {"backend": chosen.get("agent") or f.get("agent") or cfg["agent"],
             "model": chosen.get("model") or f.get("model") or cfg["model"],
             "effort": chosen.get("effort") or f.get("effort")}
    out = [first]
    for fb in f.get("fallback") or []:
        if isinstance(fb, str):
            backend, _, model = fb.partition(":")
            fb = {"agent": backend, "model": model or None}
        out.append({"backend": fb.get("agent"), "model": fb.get("model") or first["model"],
                    "effort": fb.get("effort")})
    return out


def default_input(task: dict) -> str:
    tid = task["id"]
    run = "python _echo/echo.py run tasks"
    return (f"You work on task #{tid} of echo's task system: `{run} show {tid}` (as of now below).\n"
            f"When it is done: write what was done into the task, `{run} section {tid} result \"...\"`, then "
            f"`{run} move {tid} done`. When you cannot go on: `{run} move {tid} blocked --reason \"...\"`. "
            f"Found something outside the task: `{run} finding {tid} \"...\"`.\n\n"
            + json.dumps({k: task[k] for k in ("id", "type", "title", "labels", "areas", "deps", "fields", "sections")},
                         ensure_ascii=False, indent=1))


def new_notes(store: Store, task: dict, since: str | None) -> str:
    """The task's sections set, or opened by a move, after `since`."""
    if since is None:
        return ""
    log = [e for e in store.log(task["id"]) if e["time"] >= since]
    set_names = {e["name"] for e in log if e["event"] == "section_set"}
    reached = {e["new"] for e in log if e["event"] == "moved"}
    parts = [f"## {s['name']}\n{s['text'].rstrip()}" for s in task["sections"]
             if s["name"] in set_names or s["opens_at"] in reached]
    return "\n\n".join(parts)


class Runner:
    def __init__(self, root: Path, store: Store, cfg: dict, out=sys.stdout):
        self.root, self.store, self.cfg, self.out = root, store, {**DEFAULTS, **cfg}, out
        self.db = RunnerDB(store)
        self.runs_dir = store.echo / "tasks" / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.active: dict[int, Active] = {}
        self.pending: list[tuple[int, str]] = []  # (task, message): sessions to continue
        self.waiting: dict[int, tuple[str, float]] = {}  # task -> (why its prepare asked to wait, when)
        self.last_prune = 0.0

    def say(self, text: str) -> None:
        print(f"{datetime.now().strftime('%H:%M:%S')} {text}", file=self.out, flush=True)

    def event(self, event: str, task=None, run=None, **data) -> None:
        self.db.event(event, task, run, **data)
        extra = " ".join(f"{k}={v}" for k, v in data.items() if v not in (None, ""))
        self.say(f"{event}" + (f" #{task}" if task else "") + (f" run {run}" if run else "") + (f" {extra}" if extra else ""))

    # --- type scripts ---

    def type_script(self, task: dict, step: str, payload: dict) -> tuple[int, str]:
        script = self.store.workflow.types.get(task["type"])
        if not script:
            return 0, ""
        path = self.store.echo / script
        r = subprocess.run([sys.executable, str(path), step], input=json.dumps(payload, ensure_ascii=False),
                           capture_output=True, text=True, encoding="utf-8", cwd=self.root,
                           env={**os.environ, "ECHO_ROOT": str(self.root), "PYTHONIOENCODING": "utf-8"})
        return r.returncode, (r.stdout if r.returncode == 0 else r.stdout + r.stderr).strip()

    def block(self, tid: int, reason: str) -> None:
        try:
            if self.store.get(tid)["status"] == "repeat":
                move(self.store, self.root, tid, "work", "runner")
            move(self.store, self.root, tid, "blocked", reason)
        except TaskError as e:
            self.event("move-failed", tid, to="blocked", error=str(e))
        self.event("blocked", tid, reason=reason)

    # --- starting ---

    def launch(self, tid: int, message: str = "", resume: bool = False) -> bool:
        """Prepares and starts the task's agent; False when `prepare` asked to wait (nothing changed)."""
        task = self.store.get(tid)
        deps = [self.store.get(d) for d in task["deps"]]
        last = self.db.last_run(tid)
        code, out = self.type_script(task, "prepare", {"task": task, "deps": deps, "message": message,
                                                       "resume": resume, "attempt": self.db.count(tid, "ended") + 1})
        if code != 0:
            self.block(tid, f"prepare failed: {out[-500:]}")
            return True
        chosen = json.loads(out) if out else {}
        if chosen.get("wait"):
            if self.waiting.get(tid, ("",))[0] != chosen["wait"]:
                self.event("waiting", tid, why=chosen["wait"])
            self.waiting[tid] = (chosen["wait"], time.time())
            return False
        self.waiting.pop(tid, None)
        chain = agent_chain(task, chosen, self.cfg)
        if resume and last and last["session"] and last["backend"] in agents.SESSION_BACKENDS:
            chain[0] = {"backend": last["backend"], "model": last["model"], "effort": chain[0]["effort"]}
            self.start(task, chain, chosen, message, resume_session=last["session"],
                       cwd=chosen.get("cwd") or last["cwd"])
        else:
            prefix = (message + "\n\n---\n\n") if message else ""
            self.start(task, chain, chosen, "", prompt=prefix + (chosen.get("input") or default_input(task)))
        return True

    def start(self, task: dict, chain: list[dict], chosen: dict, message: str, prompt: str = "",
              resume_session: str | None = None, cwd: str | None = None) -> None:
        tid = task["id"]
        a, rest = chain[0], chain[1:]
        cwd = cwd or chosen.get("cwd") or str(self.root)
        session = None if resume_session else agents.new_session(a["backend"])
        rid = self.db.add_run(tid, backend=a["backend"], model=a["model"], cwd=cwd)
        log = self.runs_dir / f"{rid}.log"
        prompt_file = self.runs_dir / f"{rid}.prompt.md"
        prompt_file.write_text(prompt or message, encoding="utf-8")
        job = {"backend": a["backend"], "model": a["model"], "effort": a["effort"], "prompt_file": str(prompt_file),
               "message": message if resume_session else "", "cwd": cwd, "log": str(log), "session": session,
               "resume": resume_session, "env": {**chosen.get("env", {}), SCOPE_ENV: str(tid), "ECHO_ROOT": str(self.root)}}
        out = open(log, "w", encoding="utf-8", errors="replace")
        proc = agents.start(job, out)
        chat = agents.chat_file(job)
        sid = resume_session or session
        self.db.update_run(rid, session=sid, chat=str(chat) if chat else None, log=str(log),
                           pid=proc.pid if proc else None)
        if sid:
            self.store.field(tid, "session", sid)
        if proc is None:
            out.close()
            self.db.end_run(rid, "failed", agents.MISSING_CODE, f"{a['backend']}: not found")
            self.event("agent-missing", tid, rid, backend=a["backend"])
            self.next_agent(task, rest, chosen, prompt, message)
            return
        self.active[rid] = Active(rid, tid, proc, out, job, rest)
        self.event("started", tid, rid, backend=a["backend"], model=a["model"], session=sid,
                   resume="yes" if resume_session else "")

    def next_agent(self, task: dict, rest: list[dict], chosen: dict, prompt: str, message: str) -> None:
        if not rest:
            self.block(task["id"], "no agent could run the task (see the runner log)")
            return
        self.event("fallback", task["id"], backend=rest[0]["backend"])
        full = prompt or ((message + "\n\n---\n\n") if message else "") + (chosen.get("input") or default_input(task))
        self.start(task, rest, chosen, "", prompt=full)

    def resting(self, tid: int) -> bool:
        """The task's prepare asked to wait a moment ago: do not ask again yet."""
        w = self.waiting.get(tid)
        return w is not None and time.time() - w[1] < self.cfg["wait_seconds"]

    def take(self) -> None:
        free = self.cfg["threads"] - len(self.active)
        busy = {a.task for a in self.active.values()} | {t for t in self.waiting if self.resting(t)}
        later = []
        while free > 0 and self.pending:
            tid, msg = self.pending.pop(0)
            if tid in busy:
                if self.resting(tid):
                    later.append((tid, msg))
                continue
            if self.launch(tid, msg, resume=True):
                busy.add(tid)
                free -= 1
            else:
                later.append((tid, msg))
        self.pending += later
        for t in self.store.find(statuses=["repeat"]):
            if free <= 0:
                return
            if t["id"] in busy:
                continue
            last = self.db.last_run(t["id"])
            notes = new_notes(self.store, t, last["started"] if last else None)
            move(self.store, self.root, t["id"], "work", "runner: repeat")
            if self.launch(t["id"], MESSAGES["repeat"].format(notes=notes or "(see the task)"), resume=True):
                busy.add(t["id"])
                free -= 1
            else:
                move(self.store, self.root, t["id"], "repeat", "runner: waiting")
        for t in self.store.find(statuses=[POOL], ready=True):
            if free <= 0:
                return
            running = {a.task for a in self.active.values()}
            if any(d in running for d in t["deps"]):
                continue  # a dependency moved itself to done, but its session and `finish` have not ended yet
            if t["id"] not in busy and self.store.claim(t["id"]):
                if t["id"] not in self.waiting:
                    self.event("took", t["id"], title=t["title"])
                if self.launch(t["id"]):
                    free -= 1
                else:
                    move(self.store, self.root, t["id"], POOL, "runner: waiting")

    # --- watching ---

    def learn_session(self, a: Active) -> None:
        """codex picks its session id itself and prints it in the log: kept on the run and the task once seen."""
        if a.job.get("session") or a.job.get("resume"):
            return
        sid = agents.session_of(a.job)
        if sid:
            a.job["session"] = sid
            chat = agents.chat_file(a.job)
            self.db.update_run(a.rid, session=sid, chat=str(chat) if chat else None)
            self.store.field(a.task, "session", sid)

    def stuck(self, a: Active) -> str | None:
        run = self.db.run(a.rid)
        if run["chat"] and run["chat"] == a.job["log"]:
            fresh = agents.chat_file(a.job)  # a transcript can appear after the start
            if fresh and str(fresh) != run["chat"] and fresh.exists():
                self.db.update_run(a.rid, chat=str(fresh))
                run = self.db.run(a.rid)
        chat = Path(run["chat"] or a.job["log"])
        since_cmd = agents.running_command(chat, a.job["backend"], run["session"])
        if since_cmd:
            hours = ago(since_cmd) / 3600
            return f"one command has run for {hours:.1f} h" if hours > self.cfg["command_hours"] else None
        started = run["started"]
        activity = min(ago(started), *(time.time() - p.stat().st_mtime for p in {chat, Path(a.job["log"])}
                                         if p.exists()))
        minutes = activity / 60
        return f"no activity for {minutes:.0f} min" if minutes > self.cfg["stuck_minutes"] else None

    def watch(self) -> None:
        for rid, a in list(self.active.items()):
            self.learn_session(a)
            code = a.proc.poll()
            if code is not None:
                self.finished(a, code)
                continue
            status = self.store.get(a.task)["status"]
            if status == "dropped":
                self.stop(a, "cancelled", "the task was dropped")
                continue
            why = self.stuck(a)
            if why:
                self.stop(a, "stuck", why)
                if self.db.recent(a.task, 2) == ["stuck", "stuck"]:
                    self.block(a.task, f"the agent got stuck twice ({why})")
                else:
                    self.pending.append((a.task, MESSAGES["stuck"].format(why=why)))

    def stop(self, a: Active, state: str, note: str) -> None:
        agents.kill(a.proc)
        a.out.close()
        del self.active[a.rid]
        self.db.end_run(a.rid, state, a.proc.returncode, note)
        self.event(state, a.task, a.rid, note=note)

    def finished(self, a: Active, code: int) -> None:
        a.out.close()
        del self.active[a.rid]
        task = self.store.get(a.task)
        if task["status"] == "dropped":
            self.db.end_run(a.rid, "cancelled", code)
            return
        if code != 0 and task["status"] == "work":
            self.db.end_run(a.rid, "failed", code)
            self.event("agent-failed", a.task, a.rid, code=code)
            prompt = Path(a.job["prompt_file"]).read_text(encoding="utf-8")
            self.next_agent(task, a.agents_left, {}, prompt if not a.job.get("resume") else "", a.job["message"])
            return
        self.db.end_run(a.rid, "ended", code)
        rc, out = self.type_script(task, "finish", {"task": task, "run": self.db.run(a.rid)})
        if rc != 0:
            self.event("finish-failed", a.task, a.rid, error=out[-500:])
        status = self.store.get(a.task)["status"]
        self.event("ended", a.task, a.rid, status=status)
        if status == "work":
            self.db.end_run(a.rid, "unfinished", code)
            n = self.cfg["unfinished_limit"]
            if self.db.recent(a.task, n) == ["unfinished"] * n:
                self.block(a.task, f"the session ended {n} times in a row with the task still in work")
            else:
                self.pending.append((a.task, MESSAGES["unfinished"]))

    # --- the loop ---

    def recover(self) -> None:
        """Runs left open by a runner that is gone: their tasks continue in the same sessions."""
        for r in self.db.open_runs():
            self.db.end_run(r["id"], "interrupted", None, "the runner stopped")
        for t in self.store.find(statuses=["work"]):
            last = self.db.last_run(t["id"])
            if last and last["state"] == "interrupted":
                self.pending.append((t["id"], MESSAGES["restarted"]))
                self.event("recover", t["id"], last["id"])

    def prune(self) -> None:
        if time.time() - self.last_prune < 3600:
            return
        self.last_prune = time.time()
        for log in self.db.prune(self.cfg["log_days"]):
            for p in (Path(log), Path(log).with_suffix(".prompt.md")):
                p.unlink(missing_ok=True)

    def studio_info(self) -> dict:
        """What Studio shows about this runner; sent with every beat."""
        v = self.store.echo / "VERSION"
        return {"root": str(self.root), "name": self.root.name, "started": self.started, "threads": self.cfg["threads"],
                "busy": len(self.active), "version": v.read_text(encoding="utf-8").strip() if v.exists() else None}

    def run(self, once: bool = False) -> int:
        why = self.db.acquire(self.cfg["threads"])
        if why:
            print(why, file=sys.stderr)
            return 1
        self.started = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.event("runner-started", threads=self.cfg["threads"])
        beacon = Beacon(self.studio_info, self.say).start()
        try:
            self.recover()
            while self.db.beat():
                self.prune()
                self.watch()
                self.take()
                if once and not self.active and not self.pending:
                    break
                time.sleep(self.cfg["poll_seconds"])
        except KeyboardInterrupt:
            pass
        finally:
            for a in list(self.active.values()):
                self.stop(a, "interrupted", "the runner stopped")
            self.db.release()
            beacon.stop()
            self.event("runner-stopped")
        return 0


def status(store: Store) -> dict:
    db = RunnerDB(store)
    r = db.row()
    runs = []
    for run in db.open_runs():
        t = store.get(run["task"])
        chat = Path(run["chat"]) if run["chat"] else None
        last = datetime.fromtimestamp(chat.stat().st_mtime, timezone.utc).isoformat(timespec="seconds") \
            if chat and chat.exists() else None
        runs.append({"run": run["id"], "task": t["id"], "title": t["title"], "status": t["status"],
                     "backend": run["backend"], "model": run["model"], "session": run["session"], "chat": run["chat"],
                     "log": run["log"], "cwd": run["cwd"], "started": run["started"],
                     "seconds": round(ago(run["started"])), "last_activity": last})
    return {"alive": db.alive(), "pid": r["pid"] if r else None, "host": r["host"] if r else None,
            "started": r["started"] if r else None, "heartbeat": r["heartbeat"] if r else None,
            "threads": r["threads"] if r else None, "runs": runs}
