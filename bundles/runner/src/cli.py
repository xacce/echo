"""runner: runs the released tasks with agents, one runner per clone, in its main checkout.

  start [--threads N] [--once] [--detach]   run ready tasks until stopped; N (setting `threads`, 8): agent sessions
                                            and finish steps at once (each a process); --once: until nothing is left
                                            to run; --detach: in the background (output in the logs store, runner.out)
  stop                                      ask the running runner to stop (its agents stop, running finish steps are
                                            waited for; the next start continues them)
  status [--json]                           is the runner alive, which tasks run, for how long, their sessions and
                                            chats, which finish steps run, limits, suspended chains, exclusion keys
  log [--task ID] [--tail N] [--json]       the runner's events
  spend [ID] [--json]                       what the agents spent: tokens and cost when the agent reports one, a line
                                            per run (its round: the task's n-th run) and the sums per task, per model
                                            and in all; ID: a task, or a chain's root (its tasks)

How it runs a task, its steps, hand-ins, limits and services: the runner's knowledge (`catalog prompt --area
tasks.runner`)."""
import argparse
import json
import os

from echo_ext.problems.problems import main_checkout
from echo_ext.tasks.runs import Runs
from echo_ext.tasks.store import RUN_ENV, SCOPE_ENV, Store, TaskError

from .loop import Runner, status as runner_status

SPEND = ("input", "output", "reasoning", "cache_read", "cache_write")


def _store(api, readonly: bool = False) -> Store:
    try:
        return Store(api, readonly=readonly, scoped=False)
    except TaskError as e:
        raise api.EchoError(str(e)) from None


def _main(api) -> None:
    """The runner works in the clone's main checkout: its steps and agents start from there, whatever worktree a
    person stands in."""
    main = main_checkout(api)
    if api.project.root.resolve() != main.resolve():
        raise api.EchoError(f"the runner runs in the clone's main checkout: `cd {main}` and start it there")


def start(api, argv) -> int:
    p = argparse.ArgumentParser(prog="runner start")
    p.add_argument("--threads", type=int)
    p.add_argument("--once", action="store_true")
    p.add_argument("--detach", action="store_true")
    a = p.parse_args(argv)
    for k in (SCOPE_ENV, RUN_ENV):  # started from an agent's session: the runner is no agent of that task or run
        os.environ.pop(k, None)
    _main(api)
    from echo_ext.agents import client
    client.validate(api)
    if a.detach:
        log = api.store("logs").path / "runner.out"
        rest = [x for x in argv if x != "--detach"]
        note = api.detach(api.command("runner", "start", rest), log=log)
        print(f"runner started in the background, output in {log}" + (f"\n{note}" if note else ""))
        return 0
    cfg = dict(api.settings)
    if a.threads:
        cfg["threads"] = a.threads
    with _store(api) as store:
        try:
            return Runner(api, store, cfg).run(once=a.once)
        except TaskError as e:
            raise api.EchoError(str(e)) from None


def stop(api, argv) -> int:
    argparse.ArgumentParser(prog="runner stop").parse_args(argv)
    with _store(api) as store:
        print("asked the runner to stop" if Runs(store).ask_stop() else "runner: not running")
    return 0


NOT_RUN = {"alive": False, "pid": None, "host": None, "started": None, "heartbeat": None, "threads": None, "runs": [],
           "finishing": [], "limits": {}, "waiting": {}, "suspended": {}, "exclusive": [], "syncs": {}}


def show_status(s: dict) -> str:
    waiting = s.get("waiting") or {}
    limits = []
    for b, until in s["limits"].items():
        why = waiting.get(b)
        limits.append(f"  #{b}: waiting for an agent until {until}" + (f" ({why})" if why else ""))
    limits += [f"  #{b}: waiting for an agent: {why}" for b, why in waiting.items()
               if b not in s["limits"]]
    syncs = s["syncs"]
    limits += [f"  chain #{root} suspended: its {len(held)} tasks start nothing " +
               (f"until sync #{syncs[root]} pulled dev into it" if root in syncs else
                f"(`tasks chain {root} resume`)") for root, held in s["suspended"].items()]
    limits += [f"  {k['key']}: held by {', '.join(h['name'] for h in k['held_by'])}"
               + (f"; waiting: {' '.join('#' + str(t) for t in k['waiting'])}" if k["waiting"] else "")
               for k in s["exclusive"] if k["held_by"] or k["waiting"]]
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


def status(api, argv) -> int:
    p = argparse.ArgumentParser(prog="runner status")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    with _store(api, readonly=True) as store:
        s = runner_status(store) if store.exists else NOT_RUN
    print(json.dumps(s, ensure_ascii=False, indent=1) if a.json else show_status(s))
    return 0


def log(api, argv) -> int:
    p = argparse.ArgumentParser(prog="runner log")
    p.add_argument("--task", type=int)
    p.add_argument("--tail", type=int, default=50)
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    with _store(api, readonly=True) as store:
        events = Runs(store).events(a.task, a.tail) if store.exists else []
    if a.json:
        print(json.dumps(events, ensure_ascii=False, indent=1))
        return 0
    for e in events:
        rest = {k: v for k, v in e.items() if k not in ("time", "task", "run", "event") and v not in (None, "")}
        print(f"{e['time']} {e['event']}" + (f" #{e['task']}" if e["task"] else "")
              + (f" {json.dumps(rest, ensure_ascii=False)}" if rest else ""))
    return 0


def total(spends: list[dict]) -> dict:
    out = dict.fromkeys(SPEND, 0) | {"cost": None, "runs": len(spends)}
    for s in spends:
        for k in SPEND:
            out[k] += s.get(k) or 0
        if s.get("cost") is not None:
            out["cost"] = (out["cost"] or 0) + s["cost"]
    return out


def spends(store: Store, tid: int | None) -> dict:
    """The runs' spends of task `tid` (of its chain when it heads one; all when None), with their rounds and sums."""
    tasks = None
    if tid is not None:
        store.get(tid)
        try:
            store.chain(tid)
            tasks = store.members(tid)
        except TaskError:  # it heads no chain: the task alone
            tasks = {tid}
    runs, rounds = Runs(store).spends(tasks), {}
    for r in runs:
        rounds[r["task"]] = rounds.get(r["task"], 0) + 1
        r["round"] = rounds[r["task"]]
    ok = [r for r in runs if "error" not in r["spend"]]
    by = lambda key: {k: total([r["spend"] for r in ok if r[key] == k]) for k in dict.fromkeys(r[key] for r in ok)}  # noqa: E731
    return {"runs": runs, "tasks": by("task"), "models": by("model"), "total": total([r["spend"] for r in ok])}


def fmt(s: dict) -> str:
    cost = f" ${s['cost']:.4f}" if s.get("cost") is not None else ""
    return (f"in {s['input']} out {s['output']} reasoning {s['reasoning']} cache read {s['cache_read']} "
            f"write {s['cache_write']}{cost}")


def show_spend(data: dict) -> str:
    if not data["runs"]:
        return "no spend recorded"
    lines = [f"#{r['task']} round {r['round']} run {r['run']} {r['backend']} {r['model']}: "
             + (r["spend"]["error"] if "error" in r["spend"] else fmt(r["spend"])) for r in data["runs"]]
    lines += [""] + [f"#{t}: {fmt(s)} ({s['runs']} runs)" for t, s in data["tasks"].items()]
    lines += [""] + [f"{m}: {fmt(s)} ({s['runs']} runs)" for m, s in data["models"].items()]
    return "\n".join(lines + ["", f"all: {fmt(data['total'])} ({data['total']['runs']} runs)"])


def spend(api, argv) -> int:
    p = argparse.ArgumentParser(prog="runner spend")
    p.add_argument("id", type=int, nargs="?")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    with _store(api, readonly=True) as store:
        if not store.exists:
            data = {"runs": [], "tasks": {}, "models": {}, "total": total([])}
        else:
            try:
                data = spends(store, a.id)
            except TaskError as e:
                raise api.EchoError(str(e)) from None
    print(json.dumps(data, ensure_ascii=False, indent=1) if a.json else show_spend(data))
    return 0
