"""The runner's loop: one process watches every agent and every `finish` it started; all its state is in the tasks
store (tasks' `runs`), so a restart continues the same sessions.

A task type's steps are the command its unit contributes to `tasks:types` (`<unit> <command> prepare|finish`, the
payload on stdin), run on the set the task's chain was released on (`Store.chain_build`), as is the task's agent: a
chain runs on one set from its release to its end, whatever the clone moved to meanwhile. Outside a chain: the
runner's own set."""
import json
import os
import random
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from echo_ext.agents import run as agents
from echo_ext.problems import problems
from echo_ext.studio.beacon import Beacon
from echo_ext.tasks.events import move
from echo_ext.tasks.runs import Runs, ago
from echo_ext.tasks.store import POOL, RUN_ENV, SCOPE_ENV, Store, TaskError, now, priority_of, priority_weight
from echo_ext.tasks.tiers import fallbacks, for_type, pair, resolve, type_agents

from . import procs
from .services import Services

WAITS = "(the task waits"  # in the problem of a task that has no model: closed when it has one
TTL_ENV = "CLAUDE_CODE_PROMPT_CACHE_TTL"  # claude's prompt cache: 5m or 1h
CLIENT = "python _echo/client/echo.py"
MESSAGES = {
    "restarted": "Your previous run stopped unfinished (the runner restarted). Look at what was done and continue "
                 "the task.",
    "stuck": "Nothing happened in your session for a long time ({why}). Continue the task.",
    "unfinished": "The task is still in work. Finish it and move it to done, or to blocked with the reason.",
    "limited": "Your previous run stopped: the agent hit its usage limit, which has reset now. Continue the task.",
    "network": "Your previous run stopped on a network error. Look at what was done and continue the task.",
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
    handed: float | None = None  # when the runner saw the agent hand the task in


@dataclass
class Finishing:
    """A task type's `finish`, running in the background after its session ended (tests, a PR: minutes)."""
    rid: int
    task: int
    code: int | None  # the session's exit code
    proc: subprocess.Popen
    out: object
    log: Path
    began: float = field(default_factory=time.time)


def agent_chain(api, task: dict, chosen: dict) -> list[dict]:
    """Preferred agent then fallbacks: [{"backend", "model", "effort"}]. The first agent and model: what `prepare`
    names, else the task's fields `agent` and `model`, else the agent its type has (tasks' `type_agents`), else the
    model of the task's `tier` (tasks' `tiers`); an agent without a model, a model without an agent, or none of them
    is an error: a pair is never mixed from two places. The effort: `prepare`'s, else the task's field `effort`, else
    the type's or the tier's. Task field `fallback` (each "agent:model" or {"agent", "model", "effort"}) as before."""
    f = task["fields"]
    base: dict = {}
    try:
        given = pair(chosen) or pair(f)
        if given is None:
            base = for_type(api, str(task.get("type") or "")) or {}
            if not base and not f.get("tier"):
                raise TaskError(f"it has no tier and no agent and model: `{CLIENT} tasks field {task['id']} tier "
                                f"middle`")
            base = base or resolve(api, str(f["tier"]))
            given = base["agent"], base["model"]
        rest = fallbacks(f)
    except TaskError as e:
        raise TaskError(f"task #{task['id']}: {e}") from None
    out = [{"backend": given[0], "model": given[1],
            "effort": chosen.get("effort") or f.get("effort") or base.get("effort")}]
    return out + [{"backend": fb["agent"], "model": fb["model"], "effort": fb["effort"]} for fb in rest]


def ttl_of(task: dict, chosen: dict, cfg: dict) -> str:
    """The session's prompt-cache TTL: `prepare`'s `ttl`, else the task's field, else the runner's setting."""
    return str(chosen.get("ttl") or task["fields"].get("ttl") or cfg["ttl"])


def seconds(ttl: str) -> float:
    """"5m" / "1h" / "90s" / a number of seconds."""
    ttl = ttl.strip().lower()
    unit = {"s": 1, "m": 60, "h": 3600}.get(ttl[-1:])
    try:
        return float(ttl[:-1]) * unit if unit else float(ttl)
    except ValueError:
        return 3600.0


def default_input(task: dict) -> str:
    tid = task["id"]
    run = f"{CLIENT} tasks"
    return (f"You work on task #{tid} of echo's task system: `{run} show {tid}` (as of now below).\n"
            f"When it is done: write what was done into the task, `{run} section {tid} result \"...\"`, then "
            f"`{run} move {tid} done`. When you cannot go on: `{run} move {tid} blocked --reason \"...\"`. "
            f"Found something outside the task: where it goes is in the tasks knowledge, "
            f"`{CLIENT} catalog prompt --area tasks`.\n\n"
            + json.dumps({k: task[k] for k in ("id", "type", "title", "labels", "areas", "deps", "fields", "sections")},
                         ensure_ascii=False, indent=1))


def new_notes(store: Store, task: dict, since: str | None) -> str:
    """The task's sections set, or opened by a move, after `since`."""
    if since is None:
        return ""
    log = [e for e in store.log(task["id"]) if e["time"] >= since]
    set_names = {e["name"] for e in log if e["event"] == "section_set"}
    reached = {e["new"] for e in log if e["event"] == "moved"} | {"done" for e in log if e["event"] == "handed_in"}
    parts = [f"## {s['name']}\n{s['text'].rstrip()}" for s in task["sections"]
             if s["name"] in set_names or s["opens_at"] in reached]
    return "\n\n".join(parts)


def pick_ready(ready: list[dict], rng: random.Random) -> dict:
    """The ready task for a free place. A priority level is drawn at random, each weighing 1.5 ** priority however
    many tasks it holds (so a lone urgent task does not fade in a long queue); of the level the first of `ready`
    (the lowest id) goes. A higher level is taken more often, none starves."""
    levels = sorted({priority_of(t["fields"]) for t in ready})
    level = rng.choices(levels, weights=[priority_weight(p) for p in levels])[0]
    return next(t for t in ready if priority_of(t["fields"]) == level)


def record_spend(runs: Runs, rid: int) -> None:
    """What the run's agent spent (agents' `spend`: tokens, cost) into the run's `spend`, as JSON; nothing when the
    backend tells nothing. Never fails the run: a source that cannot be read leaves its error."""
    r = runs.run(rid)
    try:
        spent = agents.spend(r["backend"] or "", r["session"], r["chat"], r["started"])
    except Exception as e:  # noqa: BLE001 - a transcript or a database of another version: the run stands
        spent = {"error": f"{type(e).__name__}: {e}"[:300]}
    if spent is not None:
        runs.update_run(rid, spend=json.dumps(spent))


class Runner:
    def __init__(self, api, store: Store, cfg: dict, out=sys.stdout, rng: random.Random | None = None):
        self.api, self.store, self.cfg, self.out = api, store, cfg, out
        self.root = api.project.root
        self.runs = Runs(store)
        self.rng = rng or random.Random()  # which ready task a free place goes to (tests give a seeded one)
        self.logs = api.store("logs").path
        self.logs.mkdir(parents=True, exist_ok=True)
        self.active: dict[int, Active] = {}
        self.finishing: dict[int, Finishing] = {}  # run -> its `finish`
        self.pending: list[tuple[int, str]] = []  # (task, message): sessions to continue
        self.waiting: dict[int, tuple[str, float]] = {}  # task -> (why its prepare asked to wait, when)
        self.retries: dict[int, int] = {}  # task -> network errors in a row
        self.excluded: dict[int, str] = {}  # task -> why it waits for an exclusion key (said once in the log)
        self.kills: dict[str, threading.Thread] = {}  # session -> the lookup killing its processes (procs)
        self.last_prune = 0.0
        self.started = None
        self.services = Services(api, self.logs, self.event)

    def say(self, text: str) -> None:
        print(f"{datetime.now().strftime('%H:%M:%S')} {text}", file=self.out, flush=True)

    def event(self, event: str, task=None, run=None, **data) -> None:
        self.runs.event(event, task, run, **data)
        extra = " ".join(f"{k}={v}" for k, v in data.items() if v not in (None, ""))
        self.say(f"{event}" + (f" #{task}" if task else "") + (f" run {run}" if run else "") + (f" {extra}" if extra else ""))

    # --- type steps ---

    def step_of(self, task: dict) -> tuple[str, str] | None:
        """(unit, command) that runs the type's steps; None for a type with no steps."""
        ref = self.store.workflow.types.get(task["type"])
        return tuple(ref.split(":", 1)) if ref else None

    def step(self, task: dict, step: str, payload: dict) -> tuple[int, str]:
        """`prepare` on the task's chain's set: (exit code, its answer or its error). A set that is gone fails it."""
        ref = self.step_of(task)
        if not ref:
            return 0, ""
        build = self.store.chain_build(task["id"])
        try:
            argv, env = self.api.command(*ref, [step], build), self.api.env(build)
        except self.api.EchoError as e:
            return 1, f"the chain's set cannot run: {e}"
        r = subprocess.run(argv, input=json.dumps(payload, ensure_ascii=False), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=self.root, env=env)
        return r.returncode, (r.stdout if r.returncode == 0 else r.stdout + r.stderr).strip()

    def step_failed(self, task: dict, step: str, out: str) -> bool:
        """A `prepare` / `finish` step of a task type that an echo unit delivers failed: echo's failure, recorded as
        such (a type of the project's own unit is the project's business). True when it was recorded."""
        ref = self.step_of(task)
        if not ref or ref[0] == "local":
            return False
        first = (out.strip().splitlines() or ["no output"])[0][:200]  # tells echo's bug from the environment's
        name = ":".join(ref)
        problems.add(self.api, f"task #{task['id']} ({task['type']}): the {step} step {name} failed ({first}): "
                               f"{out[-500:]}", source="runner", task=task["id"], echo=True,
                     kind=f"step-failed:{step}:{name}")
        return True

    def busy_tasks(self) -> set[int]:
        """Tasks with a session or a `finish` running."""
        return {a.task for a in self.active.values()} | {f.task for f in self.finishing.values()}

    def block(self, tid: int, reason: str) -> None:
        try:
            if self.store.get(tid)["status"] == "repeat":
                move(self.store, tid, "work", "runner")
            move(self.store, tid, "blocked", reason)
        except TaskError as e:
            self.event("move-failed", tid, to="blocked", error=str(e))
        self.event("blocked", tid, reason=reason)

    # --- starting ---

    def launch(self, tid: int, message: str = "", resume: bool = False) -> bool:
        """Prepares and starts the task's agent; False when `prepare` asked to wait (nothing changed)."""
        task = self.store.get(tid)
        deps = [self.store.get(d) for d in task["deps"]]
        last = self.runs.last_run(tid)
        limits = self.runs.limits()
        # Its session goes on only where the backend still holds it and is not limited; else a fresh session, and
        # prepare hears so (it gives the whole input, not only what a resume needs).
        going_on = bool(resume and last and last["session"] and last["backend"] in agents.SESSION_BACKENDS
                        and last["backend"] not in limits
                        and agents.resumable(last["backend"], last["session"], last["chat"]))
        code, out = self.step(task, "prepare", {"task": task, "deps": deps, "message": message,
                                                "resume": going_on, "attempt": self.runs.count(tid, "ended") + 1})
        if code != 0:
            self.step_failed(task, "prepare", out)
            self.block(tid, f"prepare failed: {out[-500:]}")
            return True
        chosen = json.loads(out) if out else {}
        if chosen.get("wait"):
            return self.wait(tid, chosen["wait"])
        if chosen.get("block"):  # the step found the task cannot go on: the task's matter, not echo's failure
            self.block(tid, str(chosen["block"])[-500:])
            return True
        try:
            chain = agent_chain(self.api, task, chosen)
        except TaskError as e:  # nothing wrong with the task's work: it waits, open, until someone fixes the model
            text = f"{e} {WAITS}; `{CLIENT} tasks show {tid}`)"
            if not any(p["task"] == tid and p["text"] == text for p in problems.items(self.api)):
                problems.add(self.api, text, source="runner", task=tid)  # once, also across restarts
            return self.wait(tid, str(e))
        for p in problems.items(self.api):  # the task has its model now: its waiting problem is over
            if p["task"] == tid and p["source"] == "runner" and WAITS in p["text"]:
                problems.close(self.api, [p["id"]])
        if going_on:
            self.waiting.pop(tid, None)
            self.check_ttl(task, chosen, last)
            chain[0] = {"backend": last["backend"], "model": last["model"], "effort": chain[0]["effort"]}
            self.start(task, chain, chosen, message, resume_session=last["session"],
                       cwd=chosen.get("cwd") or last["cwd"])
            return True
        # A fresh session: the last one is on a limited backend, or its backend holds it no more.
        free = [a for a in chain if a["backend"] not in limits]
        if not free:
            b = last["backend"] if resume and last and last["backend"] in limits else chain[0]["backend"]
            return self.wait(tid, f"{b}: usage limit until {limits[b]}")
        self.waiting.pop(tid, None)
        prefix = (message + "\n\n---\n\n") if message else ""
        self.start(task, free, chosen, "", prompt=prefix + (chosen.get("input") or default_input(task)))
        return True

    def check_ttl(self, task: dict, chosen: dict, last: dict) -> None:
        """A session resumed after its prompt cache expired pays its whole context again: a red flag."""
        if last["backend"] == "script":
            return
        ttl = ttl_of(task, chosen, self.cfg)
        files = [Path(p) for p in (last["chat"], last["log"]) if p and Path(p).exists()]
        if not files:
            return
        gap = time.time() - max(p.stat().st_mtime for p in files)
        if gap > seconds(ttl):
            text = (f"task #{task['id']} ({task['type']}) resumed {gap / 60:.0f} min after its session went quiet, "
                    f"past its cache TTL {ttl}: the whole context is paid again")
            problems.add(self.api, text, source="runner", task=task["id"], echo=True, kind="ttl-missed")
            self.event("ttl-missed", task["id"], gap_min=round(gap / 60), ttl=ttl)

    def wait(self, tid: int, why: str) -> bool:
        if self.waiting.get(tid, ("",))[0] != why:
            self.event("waiting", tid, why=why)
        self.waiting[tid] = (why, time.time())
        return False

    def start(self, task: dict, chain: list[dict], chosen: dict, message: str, prompt: str = "",
              resume_session: str | None = None, cwd: str | None = None) -> None:
        tid = task["id"]
        a, rest = chain[0], chain[1:]
        build = self.store.chain_build(tid)
        try:
            self.api.env(build)  # the chain's set is still there: an agent never runs on another one silently
        except self.api.EchoError as e:
            self.block(tid, f"the chain's set cannot run: {e}")
            return
        cwd = cwd or chosen.get("cwd") or str(self.root)
        session = None if resume_session else agents.new_session(a["backend"])
        rid = self.runs.add_run(tid, backend=a["backend"], model=a["model"], cwd=cwd,
                                build=build or str(self.api.set.path))
        self.store.mark_started(tid, rid)  # its exclusion keys are held from now on, across restarts
        log = self.logs / f"{rid}.log"
        prompt_file = self.logs / f"{rid}.prompt.md"
        prompt_file.write_text(prompt or message, encoding="utf-8")
        job = {"backend": a["backend"], "model": a["model"], "effort": a["effort"], "prompt_file": str(prompt_file),
               "message": message if resume_session else "", "cwd": cwd, "log": str(log), "session": session,
               "resume": resume_session, "job": chosen.get("job") or "task", "build": build,
               "env": {**chosen.get("env", {}), SCOPE_ENV: str(tid), RUN_ENV: str(rid)}}
        if a["backend"] == "claude":
            job["env"].setdefault(TTL_ENV, ttl_of(task, chosen, self.cfg))
        if resume_session and resume_session in self.kills:  # its lookup would find the resumed agent and kill it
            self.kills.pop(resume_session).join()
        out = open(log, "w", encoding="utf-8", errors="replace")
        proc = agents.start(self.api, job, out)
        chat = agents.chat_file(job)
        sid = resume_session or session
        self.runs.update_run(rid, session=sid, chat=str(chat) if chat else None, log=str(log),
                             pid=proc.pid if proc else None)
        if sid:
            self.store.field(tid, "session", sid)
        if proc is None:
            out.close()
            self.runs.end_run(rid, "failed", agents.MISSING_CODE, f"{a['backend']}: not found")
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

    def pending_now(self) -> list[tuple[int, str]]:
        """Sessions waiting to continue, but those of a suspended chain (they wait for the resume, not for the runner)
        and those waiting for an exclusion key held by a task the runner does not run (blocked, say)."""
        held, ex = self.store.suspended_tasks(), self.store.exclusion()
        return [p for p in self.pending if p[0] not in held and not ex.waits(p[0])]

    def excludes(self, ex, tid: int, skip: set) -> bool:
        """The task may not go now: another task or a chain holds one of its exclusion keys, or a waiting task
        ahead of it needs the key. Said once in the log per reason."""
        w = ex.waits(tid, skip)
        if w is None:
            self.excluded.pop(tid, None)
            return False
        if self.excluded.get(tid) != w["text"]:
            self.excluded[tid] = w["text"]
            self.event("excluded", tid, why=w["text"])
        return True

    def with_notes(self, tid: int, msg: str) -> str:
        """A queued message with the task's notes set since its last run started: the message was made before them
        (a sync's note to a task of its suspended chain, which waited in the queue for the resume)."""
        last = self.runs.last_run(tid)
        notes = new_notes(self.store, self.store.get(tid), last["started"] if last else None)
        return f"{msg}\n\nThe task has new notes:\n\n{notes}" if notes else msg

    def take(self) -> None:
        free = self.cfg["threads"] - len(self.active) - len(self.finishing)  # a `finish` runs tests: it takes a place
        running = self.busy_tasks()
        held = self.store.suspended_tasks()  # a suspended chain starts no task and no next step
        busy = running | held | {t for t in self.waiting if self.resting(t)}
        ex = self.store.exclusion()  # read again after every start: the started task holds its keys from then on
        later = []
        while free > 0 and self.pending:
            tid, msg = self.pending.pop(0)
            stopped = tid in held or tid in self.store.suspended_tasks()  # asked again: a suspend may have come meanwhile
            if tid in busy or stopped:
                if stopped or self.resting(tid) or tid in running:
                    later.append((tid, msg))
                continue
            if self.excludes(ex, tid, busy):
                later.append((tid, msg))
                continue
            if self.launch(tid, self.with_notes(tid, msg), resume=True):
                busy.add(tid)
                free -= 1
                ex = self.store.exclusion()
            else:
                later.append((tid, msg))
        self.pending += later
        for t in self.store.find(statuses=["repeat"]):
            if free <= 0:
                return
            if t["id"] in busy or t["id"] in self.store.suspended_tasks() or self.excludes(ex, t["id"], busy):
                continue
            last = self.runs.last_run(t["id"])
            notes = new_notes(self.store, t, last["started"] if last else None)
            move(self.store, t["id"], "work", "runner: repeat")
            if self.launch(t["id"], MESSAGES["repeat"].format(notes=notes or "(see the task)"), resume=True):
                busy.add(t["id"])
                free -= 1
                ex = self.store.exclusion()
            else:
                move(self.store, t["id"], "repeat", "runner: waiting")
        ready = self.store.find(statuses=[POOL], ready=True)
        skip = busy | {t["id"] for t in ready if any(d in running for d in t["deps"])}  # cannot go: come before nobody
        while free > 0 and ready:
            t = pick_ready(ready, self.rng)
            ready.remove(t)
            if t["id"] in held:
                continue
            if any(d in running for d in t["deps"]):
                continue  # a dependency moved itself to done, but its session or `finish` has not ended yet
            if t["id"] not in busy and self.excludes(ex, t["id"], skip):
                continue
            if t["id"] not in busy and self.store.claim(t["id"]):
                if t["id"] in self.store.suspended_tasks():  # suspended between the list and the claim: give it back
                    move(self.store, t["id"], POOL, "runner: chain suspended")
                    continue
                if t["id"] not in self.waiting:
                    self.event("took", t["id"], title=t["title"])
                if self.launch(t["id"]):
                    free -= 1
                    ex = self.store.exclusion()
                else:
                    move(self.store, t["id"], POOL, "runner: waiting")

    # --- watching ---

    def learn_session(self, a: Active) -> None:
        """codex picks its session id itself and prints it in the log: kept on the run and the task once seen."""
        if a.job.get("session") or a.job.get("resume"):
            return
        sid = agents.session_of(a.job)
        if sid:
            a.job["session"] = sid
            chat = agents.chat_file(a.job)
            self.runs.update_run(a.rid, session=sid, chat=str(chat) if chat else None)
            self.store.field(a.task, "session", sid)

    def stuck(self, a: Active) -> str | None:
        run = self.runs.run(a.rid)
        if run["chat"] and run["chat"] == a.job["log"]:
            fresh = agents.chat_file(a.job)  # a transcript can appear after the start
            if fresh and str(fresh) != run["chat"] and fresh.exists():
                self.runs.update_run(a.rid, chat=str(fresh))
                run = self.runs.run(a.rid)
        chat = Path(run["chat"] or a.job["log"])
        since_cmd = agents.running_command(chat, a.job["backend"], run["session"])
        if since_cmd:
            hours = ago(since_cmd) / 3600
            return f"one command has run for {hours:.1f} h" if hours > self.cfg["command_hours"] else None
        activity = min(ago(run["started"]), *(time.time() - p.stat().st_mtime for p in {chat, Path(a.job["log"])}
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
            if self.store.get(a.task)["status"] == "dropped":
                self.stop(a, "cancelled", "the task was dropped")
                continue
            if self.handed(a):
                if time.time() - a.handed >= self.cfg["handin_seconds"]:  # its work is over: the finish goes on
                    self.kill_agent(a)
                    self.finished(a, a.proc.returncode)
                continue
            why = self.stuck(a)
            if why:
                self.stop(a, "stuck", why)
                if self.runs.recent(a.task, 2) == ["stuck", "stuck"]:
                    self.block(a.task, f"the agent got stuck twice ({why})")
                else:
                    self.pending.append((a.task, MESSAGES["stuck"].format(why=why)))

    def handed(self, a: Active) -> bool:
        """Whether the agent handed its task in during this run; logged once, when first seen."""
        h = self.store.handed_in(a.task)
        if not h or h["run"] != a.rid:
            return False
        if a.handed is None:
            a.handed = time.time()
            self.event("handed-in", a.task, a.rid)
        return True

    def kill_agent(self, a: Active) -> None:
        """The agent's process tree, and any process of its session that left the tree (opencode's on Windows)."""
        agents.kill(a.proc)
        self.kill_session(self.runs.run(a.rid)["session"])

    def kill_session(self, session: str | None) -> None:
        """Kills the session's processes in a thread, kept until a resume of the session joins it (`start`)."""
        self.kills = {s: t for s, t in self.kills.items() if t.is_alive()}
        t = procs.kill_session_later(session)
        if t:
            self.kills[session] = t

    def stop(self, a: Active, state: str, note: str) -> None:
        self.kill_agent(a)
        a.out.close()
        del self.active[a.rid]
        self.runs.end_run(a.rid, state, a.proc.returncode, note)
        self.event(state, a.task, a.rid, note=note)

    def finished(self, a: Active, code: int) -> None:
        a.out.close()
        del self.active[a.rid]
        task = self.store.get(a.task)
        if task["status"] == "dropped":
            self.runs.end_run(a.rid, "cancelled", code)
            return
        handed = self.handed(a)  # first: logged also when the agent ended before a poll saw its hand-in
        failed = code != 0 and task["status"] == "work" and not handed  # handed in: its exit is no failure
        if failed and (self.limited(a, task, code) or self.retried(a, code)):
            return
        if failed:
            self.runs.end_run(a.rid, "failed", code)
            self.event("agent-failed", a.task, a.rid, code=code)
            prompt = Path(a.job["prompt_file"]).read_text(encoding="utf-8")
            self.next_agent(task, a.agents_left, {}, prompt if not a.job.get("resume") else "", a.job["message"])
            return
        self.retries.pop(a.task, None)
        # one write: between the session's end and its finish the task (done, say) must not look idle, its exclusion
        # keys free for a moment to `show` and the others reading the store
        mark = {"finish": "running", "finish_started": now()} if self.step_of(task) else {}
        self.runs.update_run(a.rid, ended=now(), state="ended", code=code, note="", **mark)
        record_spend(self.runs, a.rid)
        self.start_finish(task, a.rid, code)

    def limited(self, a: Active, task: dict, code: int) -> bool:
        """The agent stopped on its account's usage limit: not the task's fault. The backend rests until the limit
        resets; the task goes on with a fallback that is not limited, else waits for the reset."""
        log = Path(a.job["log"])
        until = agents.usage_limit(log.read_text(encoding="utf-8", errors="replace") if log.exists() else "",
                                   self.cfg["limit_minutes"])
        if until is None:
            return False
        until = until.isoformat(timespec="seconds")
        self.runs.end_run(a.rid, "limited", code, f"usage limit until {until}")
        self.runs.set_limit(a.job["backend"], until)
        self.event("limited", a.task, a.rid, backend=a.job["backend"], until=until)
        limits = self.runs.limits()
        rest = [b for b in a.agents_left if b["backend"] not in limits]
        if rest:
            prompt = Path(a.job["prompt_file"]).read_text(encoding="utf-8")
            self.next_agent(task, rest, {}, prompt if not a.job.get("resume") else "", a.job["message"])
        else:
            self.pending.append((a.task, MESSAGES["limited"]))
        return True

    def retried(self, a: Active, code: int) -> bool:
        """The agent stopped on a network error: not the task's fault. The same agent goes on with it (its session,
        when it got as far as one), up to `network_retries` times until a run ends well, then the fallbacks."""
        log = Path(a.job["log"])
        n = self.retries.get(a.task, 0)
        text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
        if n >= self.cfg["network_retries"] or not agents.network_error(text):
            return False
        self.retries[a.task] = n + 1
        self.runs.end_run(a.rid, "interrupted", code, "network error")
        self.event("retry", a.task, a.rid, backend=a.job["backend"], attempt=n + 1)
        self.pending.append((a.task, MESSAGES["network"]))
        return True

    # --- finish: in the background, the loop goes on ---

    def start_finish(self, task: dict, rid: int, code: int | None) -> None:
        ref = self.step_of(task)
        if not ref:
            self.after_finish(task["id"], rid, code, 0, "")
            return
        build = self.store.chain_build(task["id"])
        try:
            argv, env = self.api.command(*ref, ["finish"], build), self.api.env(build)
        except self.api.EchoError as e:
            self.after_finish(task["id"], rid, code, 1, f"the chain's set cannot run: {e}")
            return
        payload = self.logs / f"{rid}.finish.json"
        payload.write_text(json.dumps({"task": task, "run": self.runs.run(rid)}, ensure_ascii=False), encoding="utf-8")
        log = self.logs / f"{rid}.finish.log"
        out = open(log, "w", encoding="utf-8", errors="replace")
        self.runs.update_run(rid, finish="running", finish_started=now())  # before it starts: its keys stay held
        with open(payload, encoding="utf-8") as stdin:
            proc = subprocess.Popen(argv, stdin=stdin, stdout=out, stderr=subprocess.STDOUT, cwd=self.root, env=env,
                                    start_new_session=os.name != "nt")
        self.finishing[rid] = Finishing(rid, task["id"], code, proc, out, log)
        self.event("finishing", task["id"], rid)

    def watch_finishes(self) -> None:
        for f in list(self.finishing.values()):
            rc, why = f.proc.poll(), ""
            if rc is None:
                if time.time() - f.began < self.cfg["finish_minutes"] * 60:
                    continue
                agents.kill(f.proc)
                rc, why = f.proc.returncode or 1, f"the finish ran over {self.cfg['finish_minutes']} min and was stopped"
            self.end_finish(f, rc, why)

    def end_finish(self, f: Finishing, rc: int, why: str = "") -> None:
        f.out.close()
        del self.finishing[f.rid]
        try:
            (self.logs / f"{f.rid}.finish.json").unlink(missing_ok=True)
        except OSError:  # Windows: a process the finish started still holds it (its stdin); a leftover, never a crash
            pass
        out = f.log.read_text(encoding="utf-8", errors="replace").strip()
        self.after_finish(f.task, f.rid, f.code, rc, why or out)

    def after_finish(self, tid: int, rid: int, code: int | None, rc: int, out: str) -> None:
        if self.runs.run(rid)["finish"]:
            self.runs.update_run(rid, finish="ok" if rc == 0 else "failed")
        echoed = False
        if rc != 0:
            echoed = self.step_failed(self.store.get(tid), "finish", out)
            self.event("finish-failed", tid, rid, error=out[-500:])
        if self.store.get(tid)["status"] == "work" and self.store.handed_in(tid):
            self.settle(tid, rid, rc, out, echoed)  # a finish that moved the task itself has decided already
        status = self.store.get(tid)["status"]
        self.event("ended", tid, rid, status=status)
        if status == "work":
            self.runs.end_run(rid, "unfinished", code)
            n = self.cfg["unfinished_limit"]
            if self.runs.recent(tid, n) == ["unfinished"] * n:
                self.block(tid, f"the session ended {n} times in a row with the task still in work")
            else:
                self.pending.append((tid, MESSAGES["unfinished"]))

    def settle(self, tid: int, rid: int, rc: int, out: str, echoed: bool = False) -> None:
        """The finish of a handed-in task ended and left it in work: passed, the task is done; failed, it is blocked
        (never done on a finish that did not pass) and a problem says so (echo's, when its type is an echo unit's)."""
        if rc != 0:
            self.block(tid, f"handed in, but its finish failed: {out[-500:]}")
            if not echoed:
                problems.add(self.api, f"task #{tid} was handed in, but its finish failed; it is blocked: {out[-500:]}",
                             source="runner", task=tid)
            return
        try:
            move(self.store, tid, "done", "runner: handed in, its finish passed", judged=True)
        except TaskError as e:
            self.block(tid, f"handed in and its finish passed, but the move to done was refused: {e}")
            return
        self.event("done", tid, rid)

    def drain(self) -> None:
        """Waits for the running `finish` steps: one stopped halfway through a PR is worse than a late stop."""
        for f in list(self.finishing.values()):
            self.say(f"waiting for the finish of #{f.task}")
            f.proc.wait()
            self.end_finish(f, f.proc.returncode)

    # --- the loop ---

    def recover(self) -> None:
        """Runs left open by a runner that is gone: their agents are killed (one that survived the stop is found by
        its session), their tasks continue in the same sessions; a `finish` it did not see to the end runs again (a
        type's finish must bear a second run), and so does the finish of a handed-in task that never got one."""
        for r in self.runs.open_runs():
            self.runs.end_run(r["id"], "interrupted", None, "the runner stopped")  # first: its agent changes nothing now
            self.kill_session(r["session"])
        finishing = self.runs.finishing()
        for r in finishing:
            self.event("recover-finish", r["task"], r["id"])
            self.start_finish(self.store.get(r["task"]), r["id"], r["code"])
        for t in self.store.find(statuses=["work"]):
            if t["handed_in"]:
                if not any(r["task"] == t["id"] for r in finishing):
                    run = self.runs.last_run(t["id"])
                    if self.runs.has_run(t["handed_in"]["run"]):
                        run = self.runs.run(t["handed_in"]["run"])
                    if run is None:  # its runs pruned (log_days): no finish runs without one, nor is it done
                        self.block(t["id"], f"handed in, but its run {t['handed_in']['run']} is gone (older than "
                                            f"log_days): its finish cannot run; look at it and move it by hand")
                        continue
                    self.event("recover-handin", t["id"], run["id"])
                    self.start_finish(t, run["id"], run["code"])
                continue
            last = self.runs.last_run(t["id"])
            if last and last["state"] in ("interrupted", "limited", "unfinished"):
                self.pending.append((t["id"], MESSAGES[{"interrupted": "restarted", "limited": "limited",
                                                        "unfinished": "unfinished"}[last["state"]]]))
                self.event("recover", t["id"], last["id"])

    def prune(self) -> None:
        if time.time() - self.last_prune < 3600:
            return
        self.last_prune = time.time()
        for log in self.runs.prune(self.cfg["log_days"]):
            for p in (Path(log), Path(log).with_suffix(".prompt.md")):
                p.unlink(missing_ok=True)

    def studio_info(self) -> dict:
        """What Studio shows about this runner; sent with every beat."""
        return {"root": str(self.root), "name": self.root.name, "started": self.started, "threads": self.cfg["threads"],
                "busy": len(self.active) + len(self.finishing), "version": self.api.set.hash[:12]}

    def run(self, once: bool = False) -> int:
        type_agents(self.api)  # the settings giving every task its agent, read once per run: broken, nothing starts
        why = self.runs.acquire(self.cfg["threads"])
        if why:
            print(why, file=sys.stderr)
            return 1
        self.started = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.event("runner-started", threads=self.cfg["threads"])
        pulse = self.runs.pulse().start()
        beacon = Beacon(self.api, self.studio_info, self.say).start()
        try:
            self.recover()
            while not self.runs.stop_asked():
                self.services.check()
                self.prune()
                self.watch()
                self.watch_finishes()
                self.take()
                if once and not self.active and not self.finishing and not self.pending_now():
                    break
                time.sleep(self.cfg["poll_seconds"])
        except KeyboardInterrupt:
            pass
        finally:
            for a in list(self.active.values()):
                self.stop(a, "interrupted", "the runner stopped")
            try:
                self.drain()
            except KeyboardInterrupt:
                pass  # left running: the next start runs them again
            self.services.stop()
            self.runs.release()
            pulse.stop()
            beacon.stop()
            self.event("runner-stopped")
        return 0


def status(store: Store) -> dict:
    """The runner as `status --json` gives it (Studio reads it)."""
    runs = Runs(store)
    r = runs.row()
    out = []
    for run in runs.open_runs():
        t = store.get(run["task"])
        chat = Path(run["chat"]) if run["chat"] else None
        last = datetime.fromtimestamp(chat.stat().st_mtime, timezone.utc).isoformat(timespec="seconds") \
            if chat and chat.exists() else None
        out.append({"run": run["id"], "task": t["id"], "title": t["title"], "status": t["status"],
                    "backend": run["backend"], "model": run["model"], "session": run["session"], "chat": run["chat"],
                    "log": run["log"], "cwd": run["cwd"], "build": run["build"], "started": run["started"],
                    "seconds": round(ago(run["started"])), "last_activity": last})
    finishing = []
    for run in runs.finishing():
        t = store.get(run["task"])
        finishing.append({"run": run["id"], "task": t["id"], "title": t["title"], "status": t["status"],
                          "started": run["finish_started"], "seconds": round(ago(run["finish_started"])),
                          "log": str(Path(run["log"]).with_suffix(".finish.log")) if run["log"] else None})
    return {"alive": runs.alive(), "pid": r["pid"] if r else None, "host": r["host"] if r else None,
            "started": r["started"] if r else None, "heartbeat": r["heartbeat"] if r else None,
            "threads": r["threads"] if r else None, "runs": out, "finishing": finishing,
            "limits": runs.limits(), "suspended": {str(root): sorted(held) for root, held in store.suspended().items()},
            "exclusive": store.exclusion().table(),
            "syncs": {str(root): task for root, task in store.syncs().items()}}
