"""Tasks: echo's task system. Run through `python _echo/echo.py run tasks ...`; add --json to any read for JSON.

  add TITLE [--tier TIER] [--type T] [--label L] [--area A] [--dep ID] [--field K=V] [--body TEXT] [--backlog]
                                    make a draft, print its id; the model is a tier (junior|middle|senior, defined by
                                    "tiers" in _echo/config.json) or a direct --field agent=A --field model=M, not a
                                    mix of the two; a type that brings its own model (`own_model` in tasks.d) needs none
  backlog [add] TITLE [--body TEXT] write into the backlog: `add --backlog`, no chain, no dependencies, no model
  backlog close ID --by CHAIN       the item went into chain CHAIN (a task, not dropped): status closed, `closed_by`
                                    = CHAIN (not planned after all: `move ID dropped --reason "..."`)
  backlog reopen ID                 a closed item lies there again
  backlog adopt                     tasks labelled `backlog` before the backlog existed become items (see below)
  release ID [--dynamic]            the task and every draft it depends on: draft -> open (the runner's pool); refused
                                    while one of them has no model (see `add`) or the config has no tiers, nothing is
                                    moved then
  tier-missing TIER                 give TIER to every draft, open, repeat or blocked task that has no model (made
                                    before tiers existed), rewrite a fallback that names an agent alone with the
                                    model it inherited, and list what still needs a person; backlog items and types
                                    with their own model are left alone
  chain ID [static|dynamic]         the mode of the chain released with ID; sets it (not from a task run)
  show ID [--all]                   the task: fields, sections, findings, time per status
  list [--status S] [--label L] [--type T] [--area A] [--dep-of ID] [--text X] [--ready] [--backlog]
                                    --backlog: the items still lying there, newest first (`--status closed` the others)
  edit ID [--title T] [--type T]
  move ID STATUS [--reason TEXT]    change the status (only allowed moves; see `statuses`)
  dep ID ON [--remove]              ID starts only after ON is done
  label ID L [--remove] | area ID A [--remove]
  field ID KEY [VALUE] [--remove]   VALUE is JSON if it parses, else a string
  section ID NAME [TEXT] [--opens-at STATUS] [--append] [--remove]   TEXT `-` or absent: read stdin
  finding ID TEXT                   a note found while working, kept on the task
  log ID                            every change of the task
  statuses                          statuses, allowed moves and task types
  export [FILE] | import FILE       JSONL, one task per line

Storage: _echo/tasks/tasks.db in the main checkout (not committed); slots and worktrees find it themselves.
Statuses and moves: _echo/scripts/tasks.d/*.json, {"statuses": [...], "moves": [[from, to], ...]}, `*` = any;
also {"types": {"TYPE": "scripts/x.py"}}: a task type's script, for the runner.
A section with --opens-at shows only once the task has reached that status.
ECHO_TASK_SCOPE=ID: the caller works on task ID; it sees that task, the tasks it made and their dependencies,
and changes only those.
Backlog: a backlog item is a task labelled `backlog` (however it got the label: `add --label backlog` and `label`
follow the same rules). It takes no dependencies and no dependents, `release`, `move ID open` and the runner leave it
alone (it is not runnable as it is), and it lies there until someone sorts it out: plans it into a chain
(`backlog close`) or drops it. Writing it needs no chain, so an agent in a static chain may.
Chains: a released task heads a chain, it and everything it depends on. Until its root is done or dropped, a static
chain (the default) takes no new task or link: `add` with a dependency on it or from a task run on it, and `dep`
touching it, are refused. A dynamic chain takes them; a task added to it starts open.
Triggers (bind with `python _echo/echo.py trigger add`); scripts get ECHO_TASK_ID:
  echo:task-created    after `add`
  echo:task-changed    after edit, label, area, dep, field, section; ECHO_TASK_CHANGE names the command
  echo:finding-added   after `finding`; ECHO_FINDING_ID
  echo:task-pre-move   before `move` and each move of `release`, with ECHO_TASK_FROM and ECHO_TASK_TO; a
                       failure refuses the move
  echo:task-moved      after it, same variables
A failure of any trigger but task-pre-move is printed as a warning.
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

from tasks_lib.hooks import fire, move, warn  # noqa: E402
from tasks_lib.store import BACKLOG, CLOSED, CLOSED_BY, GONE, POOL, START, Store, TaskError, main_checkout  # noqa: E402
from tasks_lib.tiers import TIERS, assigned_model, check_given, fallbacks, load  # noqa: E402


def checkout() -> Path:
    if os.environ.get("ECHO_ROOT"):
        return Path(os.environ["ECHO_ROOT"])
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise TaskError("not inside a git repository")
    return Path(r.stdout.strip())


def parse_value(text: str):
    try:
        return json.loads(text)
    except ValueError:
        return text


def read_text(text: str | None) -> str:
    return sys.stdin.read() if text in (None, "-") else text


def fmt_time(seconds: float) -> str:
    m = int(seconds // 60)
    return f"{m // 60}h{m % 60:02d}m" if m >= 60 else f"{m}m"


def show(t: dict) -> str:
    out = [f"#{t['id']} [{t['status']}] {t['title']}", f"type: {t['type']}"]
    for k in ("labels", "areas"):
        if t[k]:
            out.append(f"{k}: {', '.join(t[k])}")
    if t["deps"]:
        out.append(f"depends on: {', '.join('#' + str(d) for d in t['deps'])}")
    if t["dependents"]:
        out.append(f"needed by: {', '.join('#' + str(d) for d in t['dependents'])}")
    for k, v in t["fields"].items():
        out.append(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}")
    out.append("time: " + ", ".join(f"{s} {fmt_time(v)}" for s, v in t["times"].items()))
    for s in t["sections"]:
        opens = f" (opens at {s['opens_at']})" if s["opens_at"] else ""
        out += ["", f"## {s['name']}{opens}", s["text"].rstrip("\n")]
    if t["findings"]:
        out += ["", "## findings"] + [f"- [{f['id']}] {f['text']}" for f in t["findings"]]
    return "\n".join(out)


def line(t: dict) -> str:
    deps = f"  <- {' '.join('#' + str(d) for d in t['deps'])}" if t["deps"] else ""
    if CLOSED_BY in t["fields"]:
        deps += f"  -> chain #{t['fields'][CLOSED_BY]}" + (" (dropped)" if t.get("chain_status") == "dropped" else "")
    labels = f"  {{{', '.join(t['labels'])}}}" if t["labels"] else ""
    return f"#{t['id']:<4} {t['status']:<8} {t['type']:<12} {t['title']}{labels}{deps}"


def emit(args, data, text: str) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=1) if args.json else text)


def make(store: Store, root: Path, title: str, *, type_="task", labels=(), areas=(), deps=(), fields=None,
         body=None, backlog=False) -> int:
    item = backlog or BACKLOG in labels  # an item touches no chain, so it joins none
    joined = None if item else store.joins({*deps, *([store.scope] if store.scope is not None else [])})
    tid = store.add(title, type_, labels, areas, deps, fields, backlog)
    if body is not None:
        store.section(tid, "description", read_text(body))
    warn(fire(root, "echo:task-created", tid))
    if joined is not None:
        move(store, root, tid, POOL, f"joined the dynamic chain {joined}")
    return tid


def backlog(args, root: Path, store: Store) -> None:
    a = args.action
    if a == "add":
        tid = make(store, root, args.title, body=args.body, backlog=True)
        emit(args, {"id": tid}, str(tid))
    elif a == "close":
        store.check_close(args.id, args.by)
        store.field(args.id, CLOSED_BY, args.by)  # first: whoever reacts to the move sees where it went
        try:
            move(store, root, args.id, CLOSED, f"planned in chain #{args.by}")
        except TaskError:
            store.field(args.id, CLOSED_BY, remove=True)
            raise
        emit(args, {"id": args.id, "closed_by": args.by}, f"#{args.id}: closed into chain #{args.by}")
    elif a == "reopen":
        store.check_reopen(args.id)
        move(store, root, args.id, START, "reopened")
        emit(args, {"id": args.id}, f"#{args.id}: lies in the backlog again")
    else:
        adopt(args, root, store)


def adopt(args, root: Path, store: Store) -> None:
    """Tasks labelled `backlog` before the backlog existed: strip their dependencies and take them out of the pool.
    One that something depends on, or that is being worked, is left as it is and reported."""
    if store.scope is not None:
        raise TaskError("adopt is not done from inside a task run")
    done, kept = [], []
    for t in store.find(labels=[BACKLOG]):
        if t["status"] in GONE:
            continue
        if t["dependents"] or t["status"] not in (START, POOL):
            why = (f"tasks {', '.join('#' + str(d) for d in t['dependents'])} depend on it" if t["dependents"]
                   else f"it is in {t['status']}")
            kept.append({"id": t["id"], "why": why})
            continue
        for d in t["deps"]:
            store.dep(t["id"], d, False)
        if t["status"] == POOL:
            move(store, root, t["id"], START, "backlog: not runnable")
        if t["deps"] or t["status"] == POOL:
            done.append(t["id"])
    text = [f"adopted: {' '.join('#' + str(t) for t in done) or 'none'}"]
    text += [f"kept #{k['id']}: {k['why']}; remove the link (`dep ID ON --remove`) or the label "
             f"(`label {k['id']} {BACKLOG} --remove`)" for k in kept]
    emit(args, {"adopted": done, "kept": kept}, "\n".join(text))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tasks", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def cmd(name, *ids):
        s = sub.add_parser(name)
        s.add_argument("--json", action="store_true")
        for i in ids:
            s.add_argument(i, type=int)
        return s

    s = cmd("add"); s.add_argument("title"); s.add_argument("--type", default="task")
    s.add_argument("--tier", choices=TIERS, help="the model tier the runner gives the task (or a direct agent and model)")
    for flag in ("--label", "--area", "--field"):
        s.add_argument(flag, action="append", default=[])
    s.add_argument("--dep", action="append", type=int, default=[]); s.add_argument("--body")
    s.add_argument("--backlog", action="store_true", help="a backlog item: no chain, no dependencies")
    b = sub.add_parser("backlog", description="Work found outside a task and ideas wait here until someone sorts "
                                               "them out. `backlog TITLE` is `backlog add TITLE`.")
    bs = b.add_subparsers(dest="action", required=True)

    def action(name, *ids):
        a = bs.add_parser(name)
        a.add_argument("--json", action="store_true")
        for i in ids:
            a.add_argument(i, type=int)
        return a
    a = action("add"); a.add_argument("title"); a.add_argument("--body")
    a = action("close", "id"); a.add_argument("--by", type=int, required=True, help="the chain (a task) it went into")
    action("reopen", "id")
    action("adopt")
    s = cmd("show", "id"); s.add_argument("--all", action="store_true", help="also sections not open yet")
    s = cmd("list")
    for flag in ("--status", "--label", "--type", "--area"):
        s.add_argument(flag, action="append", default=[])
    s.add_argument("--dep-of", type=int, help="tasks that this one depends on")
    s.add_argument("--text", default=""); s.add_argument("--ready", action="store_true", help="open, deps done")
    s.add_argument("--backlog", action="store_true", help="backlog items not closed, newest first")
    s = cmd("edit", "id"); s.add_argument("--title"); s.add_argument("--type")
    s = cmd("move", "id"); s.add_argument("status"); s.add_argument("--reason", default="")
    s = cmd("release", "id"); s.add_argument("--dynamic", action="store_true", help="the chain may grow")
    s = cmd("tier-missing"); s.add_argument("tier", choices=TIERS)
    s = cmd("chain", "id"); s.add_argument("mode", nargs="?")
    s = cmd("dep", "id", "on"); s.add_argument("--remove", action="store_true")
    for name in ("label", "area"):
        s = cmd(name, "id"); s.add_argument("value"); s.add_argument("--remove", action="store_true")
    s = cmd("field", "id"); s.add_argument("key"); s.add_argument("value", nargs="?")
    s.add_argument("--remove", action="store_true")
    s = cmd("section", "id"); s.add_argument("name"); s.add_argument("text", nargs="?")
    s.add_argument("--opens-at"); s.add_argument("--append", action="store_true"); s.add_argument("--remove", action="store_true")
    s = cmd("finding", "id"); s.add_argument("text")
    cmd("log", "id")
    cmd("statuses")
    s = cmd("export"); s.add_argument("file", nargs="?")
    s = cmd("import"); s.add_argument("file")
    return p


def run(args, root: Path, store: Store) -> int:
    c = args.cmd
    if c == "add":
        fields = {}
        for kv in args.field:
            k, sep, v = kv.partition("=")
            if not sep:
                raise TaskError(f"--field {kv!r}: expected KEY=VALUE")
            fields[k] = parse_value(v)
        if args.tier and not (args.backlog or BACKLOG in args.label):  # an item never runs: no model on it
            fields["tier"] = args.tier
        if not (args.backlog or BACKLOG in args.label):  # an item is never run: it has no model
            check_given(root, fields, args.type in store.workflow.own_model)
        tid = make(store, root, args.title, type_=args.type, labels=args.label, areas=args.area, deps=args.dep,
                   fields=fields, body=args.body, backlog=args.backlog)
        emit(args, {"id": tid}, str(tid))
    elif c == "backlog":
        backlog(args, root, store)
    elif c == "show":
        t = store.get(args.id, args.all)
        emit(args, t, show(t))
    elif c == "list":
        labels = [*args.label, BACKLOG] if args.backlog else args.label
        statuses = args.status or ([s for s in store.workflow.statuses if s not in GONE] if args.backlog else [])
        found = store.find(statuses, labels, args.type, args.area, args.text, args.ready)
        if args.backlog:
            found.sort(key=lambda t: t["id"], reverse=True)
            for t in found:
                if CLOSED_BY in t["fields"]:
                    t["chain_status"] = store.status_of(t["fields"][CLOSED_BY])
        if args.dep_of is not None:
            deps = set(store.get(args.dep_of)["deps"])
            found = [t for t in found if t["id"] in deps]
        emit(args, found, "\n".join(line(t) for t in found) or "no tasks")
    elif c == "move":
        old = move(store, root, args.id, args.status, args.reason)
        emit(args, {"id": args.id, "from": old, "to": args.status}, f"#{args.id}: {old} -> {args.status}")
    elif c == "release":
        ids = store.release_order(args.id)
        if ids:
            load(root)  # the config is always required: refuse here, not at `runner start`
        for tid in ids:  # all of them first: a refusal moves none
            task = store.get(tid)
            if BACKLOG not in task["labels"]:
                try:
                    check_given(root, task["fields"], task["type"] in store.workflow.own_model)
                except TaskError as e:
                    raise TaskError(f"task #{tid} cannot be released: {e}") from None
        for tid in ids:
            move(store, root, tid, POOL, f"released with #{args.id}")
        store.released(args.id, "dynamic" if args.dynamic else "static")
        emit(args, ids, f"released: {' '.join('#' + str(t) for t in ids)}" if ids else "nothing to release")
    elif c == "tier-missing":
        load(root)  # the tiers give the models the fallbacks inherit: no config, no command
        given, rewrote, left = [], [], []
        for task in store.find(statuses=["draft", "open", "repeat", "blocked"]):
            if BACKLOG in task["labels"] or task["type"] in store.workflow.own_model:
                continue
            fields = dict(task["fields"])
            if not (fields.get("tier") or fields.get("agent") or fields.get("model")):
                store.field(task["id"], "tier", args.tier)
                fields["tier"] = args.tier
                given.append(task["id"])
            model = assigned_model(root, fields)
            if model and fields.get("fallback"):
                # a fallback made before tiers names an agent alone: it inherited the task's model
                fb = []
                for x in fields["fallback"]:
                    if isinstance(x, dict):
                        fb.append(f"{x['agent']}:{model}" if x.get("agent") and not x.get("model") else x)
                    elif isinstance(x, str) and x and ":" not in x:
                        fb.append(f"{x}:{model}")
                    else:
                        fb.append(x)
                if fb != fields["fallback"]:
                    store.field(task["id"], "fallback", fb)
                    fields["fallback"] = fb
                    rewrote.append(task["id"])
            try:
                check_given(root, fields)
            except TaskError as e:
                left.append((task["id"], str(e)))
        text = (f"tier {args.tier} given to: {' '.join('#' + str(t) for t in given)}" if given
                else "every task has a model already")
        if rewrote:
            text += f"\nfallbacks rewritten with their model: {' '.join('#' + str(t) for t in rewrote)}"
        if left:  # what `release` refuses: the same check, so this list is what it would say
            text += "\nneeds a person: " + "; ".join(f"#{tid}: {why}" for tid, why in left)
        emit(args, given, text)
    elif c == "chain":
        mode = store.chain(args.id, args.mode)
        emit(args, {"root": args.id, "mode": mode}, f"chain #{args.id}: {mode}")
    elif c == "finding":
        fid = store.finding(args.id, args.text)
        warn(fire(root, "echo:finding-added", args.id, ECHO_FINDING_ID=fid))
        emit(args, {"id": fid}, str(fid))
    elif c == "log":
        entries = store.log(args.id)
        emit(args, entries, "\n".join(
            f"{e['time']} {e['event']} " + json.dumps({k: v for k, v in e.items() if k not in ("time", "event")},
                                                      ensure_ascii=False) for e in entries))
    elif c == "statuses":
        wf = store.workflow
        data = {"statuses": wf.statuses, "moves": sorted(wf.moves), "types": {"task": None, **wf.types}}
        emit(args, data, "\n".join(
            f"{s}: -> {', '.join(sorted(b for a, b in wf.moves if a in (s, '*') and b != s)) or 'nothing'}"
            for s in wf.statuses) + "\ntypes: task (default: one agent session with the task's text)" +
            "".join(f", {t} ({script})" for t, script in sorted(wf.types.items())))
    elif c == "export":
        text = "".join(json.dumps(t, ensure_ascii=False) + "\n" for t in store.export())
        if args.file:
            Path(args.file).write_text(text, encoding="utf-8")
        else:
            sys.stdout.write(text)
    elif c == "import":
        lines = Path(args.file).read_text(encoding="utf-8-sig").splitlines()
        ids = store.import_([json.loads(x) for x in lines if x.strip()])
        emit(args, ids, "\n".join(f"#{a} -> #{b}" for a, b in ids.items()) or "nothing to import")
    else:
        change(args, store)
        warn(fire(root, "echo:task-changed", args.id, ECHO_TASK_CHANGE=c))
    return 0


def change(args, store: Store) -> None:
    c = args.cmd
    if c == "edit":
        store.edit(args.id, args.title, args.type)
    elif c == "dep":
        store.dep(args.id, args.on, not args.remove)
    elif c in ("label", "area"):
        getattr(store, c)(args.id, args.value, not args.remove)
    elif c == "field":
        if args.value is None and not args.remove:
            raise TaskError("give a VALUE or --remove")
        if args.key == "tier" and not args.remove and args.value not in TIERS:
            raise TaskError(f"unknown tier {args.value!r}: one of {', '.join(TIERS)}")
        value = None if args.remove else parse_value(args.value)
        if args.key == "fallback" and not args.remove:  # the same rule as `add`: a fallback names its model
            fallbacks({args.key: value})
        store.field(args.id, args.key, value, args.remove)
    elif c == "section":
        text = None if args.remove else read_text(args.text)
        store.section(args.id, args.name, text, args.opens_at, args.append)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # task texts are any language; a Windows console is not
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["backlog"] and len(argv) > 1 and argv[1] not in ("add", "close", "reopen", "adopt", "-h", "--help"):
        argv.insert(1, "add")  # `backlog "title"` is `backlog add "title"`
    args = build_parser().parse_args(argv)
    try:
        root = checkout()
        return run(args, root, Store(main_checkout(root)))
    except TaskError as e:
        print(f"tasks: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
