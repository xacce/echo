"""Runner: runs the tasks of echo's task system with agents. Run through `python _echo/echo.py run runner ...`.

  start [--threads N] [--once] [--detach]   run ready tasks, N at a time (default 8), until stopped; --once: until
                                            nothing is left to run; --detach: in the background
  stop                                      ask the running runner to stop (its agents stop; next start continues them)
  status [--json]                           is the runner alive, which tasks run, for how long, their sessions and chats
  log [--task ID] [--tail N] [--json]       the runner's events

One runner per project. It takes `open` tasks whose dependencies are done and tasks in `repeat`; moves a task to
`work`; calls its type's script `prepare`; starts the agent with ECHO_TASK_SCOPE=<id>; after the session calls
`finish` and looks at the task's status. All its state is in the tasks database, so a restart continues the same
sessions.
- Agent: task fields `agent` (claude, codex, opencode, script), `model`, `effort`, `fallback` (list of "agent",
  "agent:model" or {"agent", "model", "effort"}); `prepare` may override them. A failing agent: the next fallback.
- Type scripts: `{"types": {"TYPE": "scripts/x.py"}}` in `_echo/scripts/tasks.d/*.json`. Called as
  `python x.py prepare|finish` with JSON on stdin: prepare gets {task, deps, message, attempt} and prints JSON
  {input?, agent?, model?, effort?, cwd?, env?, wait?} (input default: the task itself; wait: ask again
  later); a failure blocks the task. finish gets
  {task, run} and may change any task through `run tasks`.
- `repeat`: the same session continues with the task's new notes; the session ended with the task still in
  `work`: it continues with a reminder, 3 times in a row -> `blocked`.
- Cancel: a running task moved to `dropped` -> its agent is stopped.
- Stuck: the chat file has not grown for `stuck_minutes` (30) while no command runs, or one command runs over
  `command_hours` (4): the agent is stopped and the session continues; stuck twice in a row -> `blocked`.
- Log: events in the database and agents' output in _echo/tasks/runs/; older than `log_days` (30) are deleted.
- Studio (bundle `studio`): the runner beats to the machine's Studio page (http://echo.localhost:4747) and
  installs or updates Studio when it does not answer; `run studio open`.
Settings: "runner" in _echo/config.json: agent, model, threads, poll_seconds, stuck_minutes, command_hours,
log_days, unfinished_limit.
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
from tasks_lib.store import Store, TaskError, main_checkout  # noqa: E402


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
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    with open(log, "a", encoding="utf-8") as out:
        p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *argv], cwd=main, stdout=out,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags,
                             start_new_session=os.name != "nt", env={**os.environ, "ECHO_ROOT": str(main)})
    print(f"runner started in the background: pid {p.pid}, output in {log}")
    return 0


def show_status(s: dict) -> str:
    if not s["alive"]:
        return "runner: not running" + (f" (last heartbeat {s['heartbeat']})" if s["heartbeat"] else "")
    out = [f"runner: running, pid {s['pid']} on {s['host']}, since {s['started']}, {len(s['runs'])}/{s['threads']} busy"]
    for r in s["runs"]:
        m = r["seconds"] // 60
        out.append(f"  #{r['task']} {r['title']}: {r['backend']} {r['model'] or ''}, {m // 60}h{m % 60:02d}m, "
                   f"session {r['session'] or '-'}, chat {r['chat'] or '-'}")
    return "\n".join(out)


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
    args = p.parse_args(argv)
    try:
        root = checkout()
        main_dir = main_checkout(root)
        store = Store(main_dir)
        if args.cmd == "start":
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
