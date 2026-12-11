"""Runner: runs the tasks of echo's task system with agents. Run through `python _echo/echo.py run runner ...`.

  start [--threads N] [--once] [--detach]   run ready tasks until stopped; N (default 8): how many agent sessions and
                                            `finish` scripts run at once (not threads: each is a process of its own);
                                            --once: until nothing is left to run; --detach: in the background
  stop                                      ask the running runner to stop (its agents stop, running `finish` scripts
                                            are waited for; next start continues them)
  status [--json]                           is the runner alive, which tasks run, for how long, their sessions and chats,
                                            which `finish` scripts run
  log [--task ID] [--tail N] [--json]       the runner's events
  spend [ID] [--json]                       what the agents spent: tokens (input, output, reasoning, cache read and
                                            write) and cost when the agent reports one (opencode; claude's transcript
                                            holds none), a line per run (its round: the task's n-th run) and the sums
                                            per task, per model and in all; ID: a task, or a chain's root (its tasks)

One runner per project. It takes `open` tasks whose dependencies are done and tasks in `repeat`; moves a task to
`work`; calls its type's script `prepare`; starts the agent with ECHO_TASK_SCOPE=<id> and ECHO_TASK_RUN=<run>; after
the session starts `finish` in the background and, when it ends, looks at the task's status. A task whose `finish`
runs is busy: it is not started again, tasks depending on it wait. The heartbeat has a thread of its own: a long
`prepare` does not make the runner look gone. All its state is in the tasks database, so a restart continues the same
sessions and runs a `finish` it did not see to the end again.
- Hand-in: the agent moving its task to done hands it in when the task's type is in `"hand_in": [...]` of its
  tasks.d file (matt-flow's are) (`run tasks show` says so, the log has `handed-in`): the
  task stays in `work`; the session ends (its agent is stopped `handin_seconds`, 60, after the hand-in if it has not
  ended by then), the type's `finish` runs (it sees `handed_in` on the task) and when it passes, leaving the task in
  work, the runner moves it to done (`done` in the log); a failing finish blocks it and records a problem. A finish
  that moves the task itself (back to the agent, blocked) decides. A start runs the finish of every hand-in that has
  none running or done (one whose runs were pruned is blocked). A type not in `hand_in` keeps the old order: the
  agent moves it to done, then its finish runs.
- Stop: agents are killed with their process tree and every process of their session (found by the session id after
  a session flag in the command line, `--resume ID` / `--session-id ID` / `--session ID`, so a shell or an editor with
  the transcript path is left alone; in a thread: without psutil a lookup takes seconds, and a resume of the same
  session waits for it; codex picks its own session id, so a codex process outside the tree is not found); a run
  that is over refuses every change from its agent, so a survivor cannot move its task.
A suspended chain (`run tasks chain ID suspend`) is left alone: no task and no next step of it starts (a session
running finishes its current step and its `finish`, then waits); `resume` continues. `status` lists suspended chains.
Exclusion keys (`run tasks --help`, docs/design/exclusion.md): a task whose key another task or a chain holds is not
started, repeated or continued (a step running finishes); a task hands its key over to a task depending on it with the
same key, with no gap; when the key frees, the waiting task with the highest priority goes, then the lowest id. The log says `excluded #N why=waits for KEY held by #M` once per reason; `status`
lists the keys held and who waits.
- Agent: `"type_agents"` in _echo/config.json gives a task type its own agent, model and effort (or a tier), over
  the task's tier. Else the task's field `tier` (junior, middle, senior) gives the agent and model, from `"tiers"` in
  _echo/config.json ({"junior": {"agent": "claude", "model": "haiku"}, ...}, all three needed); or the fields `agent`
  (claude, codex, opencode, script) and `model` together, never a mix; `prepare` may name the pair itself. Also
  `effort` and `fallback` (list of "agent:model" or {"agent", "model", "effort"}). A failing agent: the next fallback.
  There is no default agent or model: without all three tiers in the config the runner does not start (the message
  has the block to add, built from an old `runner.agent` and `runner.model` when there are any); a task with neither
  a tier nor an agent and model, or with only an agent or only a model, waits in `open` with a problem
  (`run problems list`) until it is given one. A fallback names its own agent and model, "agent:model".
- Type scripts: `{"types": {"TYPE": "scripts/x.py"}}` in `_echo/scripts/tasks.d/*.json`. Called as
  `python x.py prepare|finish` with JSON on stdin: prepare gets {task, deps, message, attempt} and prints JSON
  {input?, agent?, model?, effort?, cwd?, env?, job?, wait?} (input default: the task itself; job: `tool` for a
  helper run the agent's hooks leave without echo's index, default `task`; wait: ask again later); a failure
  blocks the task. finish gets
  {task, run} and may change any task through `run tasks`; its output goes to _echo/tasks/runs/<run>.finish.log;
  over `finish_minutes` (120) it is stopped. A finish must bear a second run (after a restart). A handed-in task
  is in `work` with `handed_in` set (tasks 17): a finish checks that, not the status done; only then name its type
  in `"hand_in": ["TYPE"]`.
- Services: a bundle's long processes, `_echo/scripts/services.d/*.json` {"NAME": {"script": "scripts/x.py",
  "args": [...]}} (the arc bundle's ARC system). The runner starts them when it starts, starts one that ended again
  (at most once a minute) and stops them when it stops (what a service started finishes on its own); their output
  goes to _echo/tasks/runs/service-NAME.log; the log has service-started / service-ended.
- `repeat`: the same session continues with the task's new notes; the session ended with the task still in
  `work`: it continues with a reminder, 3 times in a row -> `blocked`.
- Usage limit: an agent that stops on its account's limit (claude `hit your session limit · resets 2:40pm`, codex
  `try again in ...`, a provider's rate limit or quota) does not fail the task: the run ends `limited`, the
  backend rests until the reset read from the message (else `limit_minutes`, 15), its tasks go to a fallback
  that is not limited or wait, then continue by themselves. `status` shows the limits.
- Network error: a run whose output ends with one (ECONNRESET, a timeout, the provider's 5xx) ends
  `interrupted` and the same agent continues it, `network_retries` (3) times in a row, then a fallback.
- Cancel: a running task moved to `dropped` -> its agent is stopped.
- Stuck: the chat file has not grown for `stuck_minutes` (30) while no command runs, or one command runs over
  `command_hours` (4): the agent is stopped and the session continues; stuck twice in a row -> `blocked`.
- Cache TTL: claude sessions get CLAUDE_CODE_PROMPT_CACHE_TTL from `prepare`'s `ttl`, the task field `ttl` or
  `ttl` (1h); a session resumed after it ran out pays its whole context again: a problem (`run problems list`).
- Log: events in the database and agents' output in _echo/tasks/runs/; older than `log_days` (30) are deleted.
- Studio (bundle `studio`): the runner beats to the machine's Studio page (http://echo.localhost:4747) and
  installs or updates Studio when it does not answer; `run studio open`.
Settings: "runner" in _echo/config.json: threads, poll_seconds, stuck_minutes, command_hours,
log_days, unfinished_limit, finish_minutes, limit_minutes, ttl, network_retries, handin_seconds.
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from runner_lib.db import RunnerDB  # noqa: E402
from runner_lib.loop import DEFAULTS, Runner, status  # noqa: E402
from studio_lib.detach import start as start_detached  # noqa: E402
from tasks_lib.store import RUN_ENV, SCOPE_ENV, Store, TaskError, main_checkout  # noqa: E402
from tasks_lib.tiers import load as load_tiers  # noqa: E402


def checkout() -> Path:
    if os.environ.get("ECHO_ROOT"):
        return Path(os.environ["ECHO_ROOT"])
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise TaskError("not inside a git repository")
    return Path(r.stdout.strip())


def config(main: Path) -> dict:
    p = main / "_echo" / "config.json"
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8-sig")).get("runner", {})


def detach(main: Path, argv: list[str]) -> int:
    log = main / "_echo" / "tasks" / "runner.out"
    note = start_detached([sys.executable, str(Path(__file__).resolve()), *argv], cwd=main, log=log,
                          env={"ECHO_ROOT": str(main)})
    print(f"runner started in the background, output in {log}" + (f"\n{note}" if note else ""))
    return 0


def show_status(s: dict) -> str:
    limits = [f"  {b}: usage limit until {until}, its tasks wait" for b, until in s["limits"].items()]
    syncs = s.get("syncs", {})
    limits += [f"  chain #{root} suspended: its {len(held)} tasks start nothing " +
               (f"until sync #{syncs[root]} pulled dev into it" if root in syncs else
                f"(`run tasks chain {root} resume`)") for root, held in s["suspended"].items()]
    limits += [f"  {k['key']}: held by {', '.join(h['name'] for h in k['held_by'])}"
               + (f"; waiting: {' '.join('#' + str(t) for t in k['waiting'])}" if k["waiting"] else "")
               for k in s.get("exclusive", []) if k["held_by"] or k["waiting"]]
    if not s["alive"]:
        return "\n".join(["runner: not running" + (f" (last heartbeat {s['heartbeat']})" if s["heartbeat"] else "")]
                         + limits)
    busy = len(s["runs"]) + len(s["finishing"])
    out = [f"runner: running, pid {s['pid']} on {s['host']}, since {s['started']}, {busy}/{s['threads']} busy"]
    for r in s["runs"]:
        m = r["seconds"] // 60
        out.append(f"  #{r['task']} {r['title']}: {r['backend']} {r['model'] or ''}, {m // 60}h{m % 60:02d}m, "
                   f"session {r['session'] or '-'}, chat {r['chat'] or '-'}")
    for f in s["finishing"]:
        m = f["seconds"] // 60
        out.append(f"  #{f['task']} {f['title']}: finish, {m // 60}h{m % 60:02d}m, log {f['log'] or '-'}")
    return "\n".join(out + limits)


SPEND = ("input", "output", "reasoning", "cache_read", "cache_write")


def total(spends: list[dict]) -> dict:
    out = dict.fromkeys(SPEND, 0) | {"cost": None, "runs": len(spends)}
    for s in spends:
        for k in SPEND:
            out[k] += s.get(k) or 0
        if s.get("cost") is not None:
            out["cost"] = (out["cost"] or 0) + s["cost"]
    return out


def spend(store: Store, tid: int | None) -> dict:
    """The runs' spends of task `tid` (of its chain when it heads one; all when None), with their rounds and sums."""
    tasks = None
    if tid is not None:
        store.get(tid)
        heads = store.db.execute("SELECT 1 FROM chains WHERE root=?", (tid,)).fetchone()
        tasks = store.members(tid) if heads else {tid}
    runs, rounds = RunnerDB(store).spends(tasks), {}
    for r in runs:
        rounds[r["task"]] = rounds.get(r["task"], 0) + 1
        r["round"] = rounds[r["task"]]
    ok = [r for r in runs if "error" not in r["spend"]]
    by = lambda key: {k: total([r["spend"] for r in ok if r[key] == k]) for k in dict.fromkeys(r[key] for r in ok)}
    return {"runs": runs, "tasks": by("task"), "models": by("model"), "total": total([r["spend"] for r in ok])}


def fmt(s: dict) -> str:
    cost = f" ${s['cost']:.4f}" if s.get("cost") is not None else ""
    return (f"in {s['input']} out {s['output']} reasoning {s['reasoning']} cache read {s['cache_read']} "
            f"write {s['cache_write']}{cost}")


def show_spend(data: dict) -> str:
    if not data["runs"]:
        return "no spend recorded (runs before runner 22, or backends that tell none: codex, script)"
    lines = [f"#{r['task']} round {r['round']} run {r['run']} {r['backend']} {r['model']}: "
             + (r["spend"]["error"] if "error" in r["spend"] else fmt(r["spend"])) for r in data["runs"]]
    lines += [""] + [f"#{t}: {fmt(s)} ({s['runs']} runs)" for t, s in data["tasks"].items()]
    lines += [""] + [f"{m}: {fmt(s)} ({s['runs']} runs)" for m, s in data["models"].items()]
    return "\n".join(lines + ["", f"all: {fmt(data['total'])} ({data['total']['runs']} runs)"])


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # task texts are any language; a Windows console is not
    argv = sys.argv[1:] if argv is None else argv
    p = argparse.ArgumentParser(prog="runner", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start"); s.add_argument("--threads", type=int); s.add_argument("--once", action="store_true")
    s.add_argument("--detach", action="store_true")
    sub.add_parser("stop")
    s = sub.add_parser("status"); s.add_argument("--json", action="store_true")
    s = sub.add_parser("log"); s.add_argument("--task", type=int); s.add_argument("--tail", type=int, default=50)
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("spend"); s.add_argument("id", type=int, nargs="?"); s.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    if args.cmd == "start":  # started from an agent's session: the runner is no agent of that task or run
        for k in (SCOPE_ENV, RUN_ENV):
            os.environ.pop(k, None)
    try:
        root = checkout()
        main_dir = main_checkout(root)
        store = Store(main_dir)
        if args.cmd == "start":
            load_tiers(main_dir)  # no tiers, no runner: a refused start leaves every task open
            if args.detach:
                return detach(main_dir, [a for a in argv if a != "--detach"])
            cfg = {**DEFAULTS, **config(main_dir)}
            if args.threads:
                cfg["threads"] = args.threads
            return Runner(main_dir, store, cfg).run(once=args.once)
        if args.cmd == "stop":
            print("asked the runner to stop" if RunnerDB(store).ask_stop() else "runner: not running")
            return 0
        if args.cmd == "status":
            st = status(store)
            print(json.dumps(st, ensure_ascii=False, indent=1) if args.json else show_status(st))
            return 0
        if args.cmd == "spend":
            data = spend(store, args.id)
            print(json.dumps(data, ensure_ascii=False, indent=1) if args.json else show_spend(data))
            return 0
        events = RunnerDB(store).events(args.task, args.tail)
        if args.json:
            print(json.dumps(events, ensure_ascii=False, indent=1))
        else:
            for e in events:
                rest = {k: v for k, v in e.items() if k not in ("time", "task", "run", "event") and v not in (None, "")}
                print(f"{e['time']} {e['event']}" + (f" #{e['task']}" if e["task"] else "")
                      + (f" {json.dumps(rest, ensure_ascii=False)}" if rest else ""))
        return 0
    except TaskError as e:
        print(f"runner: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
