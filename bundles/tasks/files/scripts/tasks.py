"""Tasks: echo's task system. Run through `python _echo/echo.py run tasks ...`; add --json to any read for JSON.

  add TITLE [--type T] [--label L] [--area A] [--dep ID] [--field K=V] [--body TEXT]   make a task, print its id
  show ID [--all]                   the task: fields, sections, findings, time per status
  list [--status S] [--label L] [--type T] [--area A] [--dep-of ID] [--text X] [--ready]
  edit ID [--title T] [--type T]
  move ID STATUS [--reason TEXT]    change the status (only allowed moves; see `statuses`)
  dep ID ON [--remove]              ID depends on ON (an epic is a task that depends on its tasks)
  label ID L [--remove] | area ID A [--remove]
  field ID KEY [VALUE] [--remove]   VALUE is JSON if it parses, else a string
  section ID NAME [TEXT] [--opens-at STATUS] [--append] [--remove]   TEXT `-` or absent: read stdin
  finding ID TEXT                   a note found while working, kept on the task
  log ID                            every change of the task
  statuses                          statuses and allowed moves
  export [FILE] | import FILE       JSONL, one task per line

Storage: _echo/tasks/tasks.db in the main checkout (not committed); slots and worktrees find it themselves.
Statuses and moves: _echo/scripts/tasks.d/*.json, {"statuses": [...], "moves": [[from, to], ...]}, `*` = any.
A section with --opens-at shows only once the task has reached that status.
ECHO_TASK_SCOPE=ID: the caller works on task ID; it sees that task, the tasks it made and their dependencies,
and changes only those.
Triggers (bind with `python _echo/echo.py trigger add`); scripts get ECHO_TASK_ID:
  echo:task-created    after `add`
  echo:task-changed    after edit, label, area, dep, field, section; ECHO_TASK_CHANGE names the command
  echo:finding-added   after `finding`; ECHO_FINDING_ID
  echo:task-pre-move   before `move`, with ECHO_TASK_FROM and ECHO_TASK_TO; a failure refuses the move
  echo:task-moved      after `move`, same variables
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

from tasks_lib.store import SCOPE_ENV, Store, TaskError, main_checkout  # noqa: E402


def checkout() -> Path:
    if os.environ.get("ECHO_ROOT"):
        return Path(os.environ["ECHO_ROOT"])
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise TaskError("not inside a git repository")
    return Path(r.stdout.strip())


def fire(root: Path, trigger: str, tid: int, **env) -> list[str]:
    """Runs the scripts bound to `trigger`; returns their errors. They see every task (no scope)."""
    from echo_lib import triggers
    from echo_lib.project import Project
    saved = dict(os.environ)
    os.environ.pop(SCOPE_ENV, None)
    os.environ.update({"ECHO_TASK_ID": str(tid), **{k: str(v) for k, v in env.items()}})
    try:
        return triggers.run(Project(root), trigger, [])
    finally:
        os.environ.clear()
        os.environ.update(saved)


def warn(errors: list[str]) -> None:
    for e in errors:
        print(f"warning: {e}", file=sys.stderr)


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
    labels = f"  {{{', '.join(t['labels'])}}}" if t["labels"] else ""
    return f"#{t['id']:<4} {t['status']:<8} {t['type']:<12} {t['title']}{labels}{deps}"


def emit(args, data, text: str) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=1) if args.json else text)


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
    for flag in ("--label", "--area", "--field"):
        s.add_argument(flag, action="append", default=[])
    s.add_argument("--dep", action="append", type=int, default=[]); s.add_argument("--body")
    s = cmd("show", "id"); s.add_argument("--all", action="store_true", help="also sections not open yet")
    s = cmd("list")
    for flag in ("--status", "--label", "--type", "--area"):
        s.add_argument(flag, action="append", default=[])
    s.add_argument("--dep-of", type=int, help="tasks that this one depends on")
    s.add_argument("--text", default=""); s.add_argument("--ready", action="store_true", help="open, deps done")
    s = cmd("edit", "id"); s.add_argument("--title"); s.add_argument("--type")
    s = cmd("move", "id"); s.add_argument("status"); s.add_argument("--reason", default="")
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
        tid = store.add(args.title, args.type, args.label, args.area, args.dep, fields)
        if args.body is not None:
            store.section(tid, "description", read_text(args.body))
        warn(fire(root, "echo:task-created", tid))
        emit(args, {"id": tid}, str(tid))
    elif c == "show":
        t = store.get(args.id, args.all)
        emit(args, t, show(t))
    elif c == "list":
        found = store.find(args.status, args.label, args.type, args.area, args.text, args.ready)
        if args.dep_of is not None:
            deps = set(store.get(args.dep_of)["deps"])
            found = [t for t in found if t["id"] in deps]
        emit(args, found, "\n".join(line(t) for t in found) or "no tasks")
    elif c == "move":
        old = store.check_move(args.id, args.status)
        env = {"ECHO_TASK_FROM": old, "ECHO_TASK_TO": args.status}
        errors = fire(root, "echo:task-pre-move", args.id, **env)
        if errors:
            raise TaskError("move refused:\n" + "\n".join(errors))
        store.move(args.id, args.status, args.reason)
        warn(fire(root, "echo:task-moved", args.id, **env))
        emit(args, {"id": args.id, "from": old, "to": args.status}, f"#{args.id}: {old} -> {args.status}")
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
        data = {"statuses": wf.statuses, "moves": sorted(wf.moves)}
        emit(args, data, "\n".join(
            f"{s}: -> {', '.join(sorted(b for a, b in wf.moves if a in (s, '*') and b != s)) or 'nothing'}"
            for s in wf.statuses))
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
        store.field(args.id, args.key, None if args.remove else parse_value(args.value), args.remove)
    elif c == "section":
        text = None if args.remove else read_text(args.text)
        store.section(args.id, args.name, text, args.opens_at, args.append)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        root = checkout()
        return run(args, root, Store(main_checkout(root)))
    except TaskError as e:
        print(f"tasks: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
