"""Tasks: echo's task system. `python _echo/client/echo.py tasks <command> ...`; add --json to any read for JSON.

  add TITLE [--agent-tag TAG ...] [--model-tag TAG] [--type T] [--label L] [--area A] [--dep ID] [--field K=V] [--body TEXT] [--backlog] [--key K]
                                    make a draft, print its id. Tags default from the task type.
                                    Omit the model for a tagged command without a model.
                                    --key: an idempotency key (letters, digits, . _ : -): the task made with it is
                                    printed and nothing is made (--json: {id, new}); the check and the make are one
                                    transaction (the description too), so a caller retrying after a stop never makes
                                    a second one. The key answers only the same task (maker, title, type, labels,
                                    areas, deps, fields, description): asked as another one, it is an error
  spawn ID TITLE [--agent-tag TAG ...] [--model-tag TAG] [--type T] [--label L] [--area A] [--field K=V] [--body TEXT]
                                    ID makes a task on the fly (its own run, or a type's steps): it depends on ID and
                                    takes ID's place, in a static chain too (see Spawn below); prints its id
  backlog [add] TITLE [--body TEXT] write into the backlog: `add --backlog`, no chain, no dependencies, no model
  backlog close ID --by CHAIN       the item went into chain CHAIN (a task, not dropped): status closed, `closed_by`
                                    = CHAIN (not planned after all: `move ID dropped --reason "..."`)
  backlog reopen ID                 a closed item lies there again
  backlog adopt                     tasks labelled `backlog` before the backlog existed become items (see below)
  release ID [--dynamic] [--suspended] [--priority N] [--exclusive KEY]... [--key K]
                                    the task and every draft it depends on: draft -> open (the runner's pool);
                                    refused while one of them has no selection tags (see `add`), nothing is moved then;
                                    --suspended: the chain starts out suspended, nothing runs before `chain ID resume`;
                                    --key: refused unless ID is the task made with that add key and unchanged since;
                                    --priority N: the priority of every unfinished task of the chain, all or none; it
                                    replaces a priority set on a task before; 0 removes the field;
                                    --exclusive KEY: the chain holds KEY (see Exclusion below)

  chain ID [static|dynamic]         the mode of the chain released with ID; sets it (not from a task run)
  chain ID suspend | resume         ID: the chain's root or any task in it; put the whole chain out / continue it
  chain ID sync                     pull dev into the chain: suspend it and open a task of the type `sync` (a workflow
                                    unit's, matt-flow) that does it; the chain resumes when it is synced
  chain ID synced                   the sync is over (its workflow says so): resume, unless suspended by hand
  chain ID build                    the chain runs on the set this command runs on from now on (the user's word: its
                                    set has a bug of echo's fixed since); not from a task run
  chain ID exclusive [KEY...] [--remove]
                                    the chain's exclusion keys (ID: its root or any task of it; a task not released
                                    yet: the chain it will head); --remove: the keys go (all when none named); no KEY,
                                    no --remove: print them
  chains [--suspended]              the chains going: root, mode, suspended or not, their tasks, their build
  exclusive                         every exclusion key: who holds it now, who waits for it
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
  status                            the person's picture (JSON, read only): every chain in flight, its step and what
                                    waits; a task run may not ask for it
  help                              this text
  export [FILE] | import FILE       JSONL, one task per line

Priority: the field `priority`, an integer from -10 to 10, default 0 (`field ID priority N`, `--field priority=N` on
`add`; any other value is refused). Among the open tasks that are ready the runner draws a priority level at random,
each level weighing 1.5 ** priority however many tasks it holds, then takes the lowest id of the level: a higher
priority is taken more often, a lower one still gets its turn, equal priorities go by id. Sessions to continue and
`repeat` tasks are not chosen by priority: they go first. `list` prints `pN` when not 0; `show --json` has `priority`
(0 when unset) besides the field. A `priority` field that is no priority (an old or imported value) counts as 0 and
`list` and `show` say so.

Storage: the clone store `tasks` (sqlite, not in git), shared by every worktree and slot.
Statuses and moves: the point `tasks:workflow`, {"statuses": [...], "moves": [[from, to], ...]}, `*` = any; task
types: the point `tasks:types`, one entry per type: its `command` (the contributing unit's command that runs its
steps, for the runner), `hand_in` (its finish knows the hand-in, below), `agent_tags`, `model_tag`, `mechanical_tag`, `exclusive`
and how the status view reads it. `python _echo/client/echo.py explain tasks:types` says it all.
Chain build: a chain runs on the set it was released on (`chains` shows it as `build`); `chain ID build` moves it to
the set the command runs on, on the user's word.
A section with --opens-at shows only once the task has reached that status.
ECHO_TASK_SCOPE=ID: the caller works on task ID; it reads that task, what it depends on, the tasks those made in turn,
for a sync task the chain it syncs, and any backlog item (by id or `list --backlog`), and changes only task ID and the tasks it made.
Hand-in: the runner gives its agent ECHO_TASK_RUN=RUN too. That agent moving its task (of a type in `hand_in`) to
done hands it in: the task
stays in `work`, `list` marks it `[handed in]`, `show` says since when; the runner runs its type's finish and moves it
to done when that passes (a finish may move it elsewhere: back to the agent, blocked). The hand-in also tells the point
`tasks:handed-in` with the task's work context (below), so a unit that keeps a link to the task records it then; a
repeated hand-in (the finish sent the task back) tells it again, and what it kept stays. The context says where the
work was: `folder` is the folder the agent's run was started in (`runs`), `branch` is ECHO_TASK_BRANCH, which a
workflow's prepare puts in the agent's env (`prepare` returns `env`). A run that is over (the runner
stopped or ended it) changes nothing any more: an agent that outlived it is refused. A move without a run (a person,
a script), or of a type not in `hand_in`, moves as asked (the finish runs after it, as before the hand-in).
Backlog: a backlog item is a task labelled `backlog` (however it got the label: `add --label backlog` and `label`
follow the same rules). It takes no dependencies and no dependents, `release`, `move ID open` and the runner leave it
alone (it is not runnable as it is), and it lies there until someone sorts it out: plans it into a chain
(`backlog close`) or drops it. Writing it needs no chain, so an agent in a static chain may.
Chains: a released task heads a chain, it and everything it depends on. Until its root is done or dropped, a static
chain (the default) takes no new task or link: `add` with a dependency on it or from a task run on it, and `dep`
touching it, are refused. A dynamic chain takes them; a task added to it starts open.
Spawn: a running task hands part of its step to a new task: `spawn ID TITLE`. What waited for ID waits for the new one,
which depends on ID; a chain ID heads is headed by the new one (mode, suspension, sync, exclusion keys); the keys go on
along the dependency as always. Allowed in a static chain: the plan does not grow, the step does. The new task opens at
once when ID is in a chain going or is not a draft, else it is a draft. ID then finishes as usual (e.g. the merge script spawns the agent
that resolves what it could not, and completes itself).
A suspended chain: the runner starts no task of it and no next step (a task running finishes its current step, then
waits); statuses stay as they are. `list` and `show` mark its tasks `suspended`. A task in several suspended chains
waits for all of them to resume; with its id given, suspend and resume refuse when it sits in more than one chain.
A task that joins a dynamic chain (added with a dependency on a member, or by a member's run) is of the chain, so a
suspension holds it too. `show` says when a task waits for a task of a suspended chain.
Sync (by hand, the exception: in the normal flow a chain meets dev when it is merged): `chain ID sync` suspends the
chain for a new open task of the type `sync`, outside the chain, field `sync_of` = the chain's root, priority 10.
`list`, `show` and `chains` mark the chain suspended for sync #N. When the sync's workflow calls `chain ID synced` the
chain resumes by itself; one suspended by hand before (or with `suspend` during the sync) stays suspended, synced;
`resume` during the sync lets it go on after. The sync task dropped: the chain stays suspended (resume it by hand).
Exclusion: tasks or chains that never run at the same time. A key is a string (no spaces
or commas). A task holds the keys of its type (`exclusive` of its `tasks:types` entry) and of its field
`exclusive` (a key or a list), from its first start until it is done or dropped (every round, repeat, retry and its
finish; blocked keeps holding: dropping it releases them). A task depending on it (directly or along any dependency
path, tasks without the key in between too) with the same key, out of draft by then, takes the key over when it is
done, with no gap: tasks in a row with a key hold it from the first's start to the last's done. A dropped holder hands
nothing over, and a task that depends on a dropped one takes nothing. A chain (`chain ID exclusive KEY...`, `release --exclusive`) holds its keys from the
first start of one of its tasks until its root is done or dropped; a task of the chain does not wait for the chain's
keys. The runner starts, repeats and continues
no task whose key another holds (a step running finishes); when a key frees, the waiting task with the highest
priority goes, then the lowest id. `list` and `show` say `waits for KEY held by #N`; `show --json` has `exclusive`
{keys, holds, handed, waits}.
Points (contribute in unit.json; payloads are JSON):
  tasks:created      call, after `add` and `spawn`: {"id"}
  tasks:changed      call, after edit, label, area, dep, field, section: {"id", "change": the command}
  tasks:finding      call, after `finding`: {"id", "finding": its id}
  tasks:before-move  veto (every handler runs), before `move` and each move of `release`: {"id", "from", "to"};
                     a refusal (or a failing handler) refuses the move
  tasks:moved        call, after it, the same payload
  tasks:handed-in    call, after a hand-in: the task's work context {"id", "type", "title", "status", "areas",
                     "roots", "chain_branches", "folder", "branch", "handed_in"} (roots: every released chain that
                     holds it, closed ones too; chain_branches: the branches its `chain:<name>` labels name; folder:
                     the cwd its run started in; branch: ECHO_TASK_BRANCH of a workflow's prepare env). A unit that
                     links something to the task keeps it there (tests: the tests the task made, their creator, chain
                     roots, areas, commit)
A failing handler of a call point is printed as a warning. Handlers see every task (the run's scope is lifted).
"""
import argparse
import json
import os
import sys
from pathlib import Path

from .events import check_move, fire, move, warn
from .store import (BACKLOG, CLOSED, CLOSED_BY, GONE, POOL, PRIORITY_LIMIT, SCOPE_ENV, START, SYNC, SYNC_OF,
                    KeyTaken, Store, TaskError, priority_problem, selection)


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
    if t["waits_for_suspended"] and not t["suspended"]:
        out.append(f"waits for suspended chain {', '.join('#' + str(r) for r in t['waits_for_suspended'])}")
    if t["suspended"]:
        out.append(f"suspended: chain {', '.join(held(t))} (the runner starts nothing of it)")
    if t.get("handed_in"):
        h = t["handed_in"]
        out.append(f"handed in: run {h['run']} at {h['time']}; done when the runner's finish of it passed")
    ex = t.get("exclusive") or {}
    if ex.get("keys"):
        out.append(f"exclusive: {', '.join(ex['keys'])}" + (f" (holds {', '.join(ex['holds'])})" if ex["holds"] else "")
                   + "".join(f"; {k} handed over from #{t}" for k, t in sorted((ex.get("handed") or {}).items())))
    if ex.get("waits"):
        out.append(ex["waits"]["text"])
    for k in ("labels", "areas"):
        if t[k]:
            out.append(f"{k}: {', '.join(t[k])}")
    if t["deps"]:
        out.append(f"depends on: {', '.join('#' + str(d) for d in t['deps'])}")
    if t["dependents"]:
        out.append(f"needed by: {', '.join('#' + str(d) for d in t['dependents'])}")
    for k, v in t["fields"].items():
        out.append(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}")
    if "priority" in t["fields"] and priority_problem(t["fields"]["priority"]):
        out.append("priority ignored: " + priority_problem(t["fields"]["priority"]) + "; it counts as 0")
    out.append("time: " + ", ".join(f"{s} {fmt_time(v)}" for s, v in t["times"].items()))
    for s in t["sections"]:
        opens = f" (opens at {s['opens_at']})" if s["opens_at"] else ""
        out += ["", f"## {s['name']}{opens}", s["text"].rstrip("\n")]
    if t["findings"]:
        out += ["", "## findings"] + [f"- [{f['id']}] {f['text']}" for f in t["findings"]]
    return "\n".join(out)


def held(t: dict) -> list[str]:
    """The suspended chains of the task, `#ROOT` or `#ROOT for sync #N`."""
    return [f"#{r}" + (f" for sync #{t['sync'][str(r)]}" if str(r) in t.get("sync", {}) else "") for r in t["suspended"]]


def line(t: dict) -> str:
    deps = f"  <- {' '.join('#' + str(d) for d in t['deps'])}" if t["deps"] else ""
    if CLOSED_BY in t["fields"]:
        deps += f"  -> chain #{t['fields'][CLOSED_BY]}" + (" (dropped)" if t.get("chain_status") == "dropped" else "")
    labels = f"  {{{', '.join(t['labels'])}}}" if t["labels"] else ""
    prio = f"  p{t['priority']}" if t["priority"] else ""
    if "priority" in t["fields"] and priority_problem(t["fields"]["priority"]):
        prio = f"  [priority {json.dumps(t['fields']['priority'], ensure_ascii=False)} ignored: counts as 0]"
    hold = f"  [suspended {', '.join(held(t))}]" if t["suspended"] else ""
    hold += "  [handed in]" if t.get("handed_in") else ""
    if (t.get("exclusive") or {}).get("waits"):
        hold += f"  [{t['exclusive']['waits']['text']}]"
    return f"#{t['id']:<4} {t['status']:<8} {t['type']:<12} {t['title']}{labels}{prio}{deps}{hold}"


def emit(args, data, text: str) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=1) if args.json else text)


def make(store: Store, title: str, *, type_="task", labels=(), areas=(), deps=(), fields=None,
         body=None, backlog=False, key=None) -> int:
    """BODY is the resolved description text (the caller has read a file or stdin already, so a body that is just
    `-` from a file stays literal), written in add's transaction. KEY: add's idempotency key; the same task made
    with it already raises KeyTaken and nothing is made, written or fired again (`created` is a best-effort
    notification, as ever; a draft that should have joined a dynamic chain and did not, its maker stopped first,
    joins it now); a task made with it as another one is a TaskError."""
    item = backlog or BACKLOG in labels  # an item touches no chain, so it joins none
    joined = None if item else store.joins({*deps, *([store.scope] if store.scope is not None else [])})
    try:
        tid = store.add(title, type_, labels, areas, deps, fields, backlog, key=key, description=body)
    except KeyTaken as e:
        if joined is not None:
            join(store, e.tid, joined)
        raise
    warn(fire(store, "created", {"id": tid}))
    if joined is not None:
        join(store, tid, joined)
    return tid


def join(store: Store, tid: int, root: int) -> None:
    """The new draft TID of the dynamic chain ROOT opens with it, through `before-move`; only a draft: one another
    caller (a retried add racing its first) opened already is left as it is."""
    if store.get(tid)["status"] != START:
        return
    errors = check_move(store, tid, START, POOL)
    if errors:
        raise TaskError(f"#{tid}: move refused:\n" + "\n".join(errors))
    if store.move_from(tid, START, POOL, f"joined the dynamic chain {root}"):
        warn(fire(store, "moved", {"id": tid, "from": START, "to": POOL}))


def backlog(args, store: Store) -> None:
    a = args.action
    if a == "add":
        body = read_text(args.body) if args.body is not None else None
        tid = make(store, args.title, body=body, backlog=True)
        emit(args, {"id": tid}, str(tid))
    elif a == "close":
        store.check_close(args.id, args.by)
        store.field(args.id, CLOSED_BY, args.by)  # first: whoever reacts to the move sees where it went
        try:
            move(store, args.id, CLOSED, f"planned in chain #{args.by}")
        except TaskError:
            store.field(args.id, CLOSED_BY, remove=True)
            raise
        emit(args, {"id": args.id, "closed_by": args.by}, f"#{args.id}: closed into chain #{args.by}")
    elif a == "reopen":
        store.check_reopen(args.id)
        move(store, args.id, START, "reopened")
        emit(args, {"id": args.id}, f"#{args.id}: lies in the backlog again")
    else:
        adopt(args, store)


def adopt(args, store: Store) -> None:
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
            move(store, t["id"], START, "backlog: not runnable")
        if t["deps"] or t["status"] == POOL:
            done.append(t["id"])
    text = [f"adopted: {' '.join('#' + str(t) for t in done) or 'none'}"]
    text += [f"kept #{k['id']}: {k['why']}; remove the link (`dep ID ON --remove`) or the label "
             f"(`label {k['id']} {BACKLOG} --remove`)" for k in kept]
    emit(args, {"adopted": done, "kept": kept}, "\n".join(text))


def sync_chain(args, store: Store) -> None:
    """`chain ID sync`: the chain is suspended for a new open task of the type sync, outside the chain."""
    chain = store.check_sync(args.id)
    tid = make(store, f"Sync: chain #{chain} with dev", type_=SYNC,
               fields={SYNC_OF: chain, "priority": PRIORITY_LIMIT},
               body=f"Pull dev into chain #{chain} and the branches of its tasks still in progress, resolve the "
                    "conflicts, run the chain's tests. The chain is suspended meanwhile and resumes when it is synced.")
    held = store.start_sync(chain, tid)  # before the move: the runner must not take the sync while the chain still runs
    move(store, tid, POOL, f"sync of chain #{chain}")
    emit(args, {"root": chain, "sync": tid, "held": held},
         f"chain #{chain}: suspended for sync #{tid}; " +
         ("it stays suspended after it (suspended by hand before)" if held else "it resumes by itself when synced"))


def exclusive_chain(args, store: Store) -> None:
    """`chain ID exclusive [KEY...] [--remove]`: the keys of the chain."""
    if args.keys or args.remove:
        d = store.exclusive(args.id, args.keys, args.remove)
    else:
        d = store.exclusive_of(store.exclusive_root(args.id))
    emit(args, d, f"chain #{d['root']}: " + (", ".join(d["keys"]) or "no keys"))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tasks", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def cmd(name, *ids):
        s = sub.add_parser(name)
        s.add_argument("--json", action="store_true")
        for i in ids:
            s.add_argument(i, type=int)
        return s

    def creation(name, *ids):
        s = cmd(name, *ids)
        s.add_argument("title")
        s.add_argument("--type", default="task")
        s.add_argument("--agent-tag", dest="agent_tags", action="append")
        s.add_argument("--model-tag")
        for flag in ("--label", "--area", "--field"):
            s.add_argument(flag, action="append", default=[])
        s.add_argument("--field-file", action="append", default=[],
                       help="KEY=FILE: the field's JSON or text value read from FILE")
        s.add_argument("--body", help="TEXT, or `-` for stdin")
        s.add_argument("--body-file", help="FILE: the description read from FILE")
        return s

    s = creation("add")
    s.add_argument("--dep", action="append", type=int, default=[])
    s.add_argument("--backlog", action="store_true", help="a backlog item: no chain, no dependencies")
    s.add_argument("--key", help="an idempotency key: the task made with it is the answer, nothing is made again")
    creation("spawn", "id")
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
    s.add_argument("--key", help="refused unless ID is the task made with this add key, unchanged since")
    s.add_argument("--suspended", action="store_true", help="the chain starts out suspended")
    s.add_argument("--priority", type=int, help="set this priority on every unfinished task of the chain")
    s.add_argument("--exclusive", action="append", default=[], metavar="KEY", help="the chain holds this key")
    s = cmd("chain", "id"); s.add_argument("mode", nargs="?"); s.add_argument("keys", nargs="*")
    s.add_argument("--remove", action="store_true", help="exclusive: the keys go")
    cmd("exclusive")
    s = cmd("chains"); s.add_argument("--suspended", action="store_true", help="only the suspended ones")
    s = cmd("dep", "id", "on"); s.add_argument("--remove", action="store_true")
    for name in ("label", "area"):
        s = cmd(name, "id"); s.add_argument("value"); s.add_argument("--remove", action="store_true")
    s = cmd("field", "id"); s.add_argument("key"); s.add_argument("value", nargs="?")
    s.add_argument("--from-file", help="FILE: the value read from FILE (instead of VALUE)")
    s.add_argument("--remove", action="store_true")
    s = cmd("section", "id"); s.add_argument("name"); s.add_argument("text", nargs="?")
    s.add_argument("--from-file", help="FILE: the text read from FILE (instead of TEXT)")
    s.add_argument("--opens-at"); s.add_argument("--append", action="store_true"); s.add_argument("--remove", action="store_true")
    s = cmd("finding", "id"); s.add_argument("text")
    cmd("log", "id")
    cmd("statuses")
    cmd("status")
    s = cmd("export"); s.add_argument("file", nargs="?")
    s = cmd("import"); s.add_argument("file")
    return p


def file_text(path: str, flag: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8-sig")
    except OSError as e:
        raise TaskError(f"{flag} {path}: {e}") from None


def body_arg(args) -> str | None:
    """The description text: from --body-file literally (a lone dash is text), else --body with stdin for `-`."""
    if args.body_file is not None:
        return file_text(args.body_file, "--body-file")
    return read_text(args.body) if args.body is not None else None


def given_fields(args, store: Store, check: bool = True) -> dict:
    fields = {}
    for kv in args.field:
        k, sep, v = kv.partition("=")
        if not sep:
            raise TaskError(f"--field {kv!r}: expected KEY=VALUE")
        fields[k] = parse_value(v)
    for kv in getattr(args, "field_file", None) or []:
        k, sep, path = kv.partition("=")
        if not sep:
            raise TaskError(f"--field-file {kv!r}: expected KEY=FILE")
        fields[k] = parse_value(file_text(path, f"--field-file {k}"))
    for key in ("agent_tags", "model_tag"):
        if getattr(args, key) is not None:
            fields[key] = getattr(args, key)
    if check:
        fields.update(selection({**store.workflow.defaults.get(args.type, {}), **fields}))
    return fields


def run(args, store: Store) -> int:
    c = args.cmd
    if c == "add":
        # an item is never run: it has no model
        fields = given_fields(args, store, check=not (args.backlog or BACKLOG in args.label))
        try:
            tid = make(store, args.title, type_=args.type, labels=args.label, areas=args.area, deps=args.dep,
                       fields=fields, body=body_arg(args), backlog=args.backlog, key=args.key)
            new = True
        except KeyTaken as e:
            tid, new = e.tid, False
        emit(args, {"id": tid, **({"new": new} if args.key is not None else {})}, str(tid))
    elif c == "spawn":
        fields = given_fields(args, store)
        body = body_arg(args)  # read and validated before spawning: a bad file leaves no draft behind
        tid, opens = store.spawn(args.id, args.title, args.type, args.label, args.area, fields)
        if body is not None:
            store.section(tid, "description", body)
        warn(fire(store, "created", {"id": tid}))
        if opens:
            move(store, tid, POOL, f"spawned by #{args.id}")
        emit(args, {"id": tid, "status": POOL if opens else START}, str(tid))
    elif c == "backlog":
        backlog(args, store)
    elif c == "show":
        t = store.get(args.id, args.all, exclusion=True)
        emit(args, t, show(t))
    elif c == "list":
        labels = [*args.label, BACKLOG] if args.backlog else args.label
        statuses = args.status or ([s for s in store.workflow.statuses if s not in GONE] if args.backlog else [])
        found = store.find(statuses, labels, args.type, args.area, args.text, args.ready, exclusion=True,
                           backlog=args.backlog or BACKLOG in args.label)  # a task run lists the backlog only on ask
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
        handing = store.hands_in(args.id, args.status)
        old = move(store, args.id, args.status, args.reason)
        if handing:
            emit(args, {"id": args.id, "from": old, "to": old, "handed_in": True},
                 f"#{args.id}: handed in; it stays {old} while the runner runs its finish (its type's checks: tests, "
                 "PR), then it is done. Your work on it is over: end your session.")
        else:
            emit(args, {"id": args.id, "from": old, "to": args.status}, f"#{args.id}: {old} -> {args.status}")
    elif c == "release":
        # Checked, then every draft's before-move veto (a refusal moves none), then one transaction checks it all again
        # and writes the priority, the keys, the chain and the moves (a stop leaves the drafts as they were; a draft a
        # key's maker never made, or changed, or one another writer added meanwhile is never opened); told after.
        plan = {"key": args.key, "suspended": args.suspended, "priority": args.priority, "keys": args.exclusive or ()}
        ids = store.release_plan(args.id, **plan)
        errors = [f"#{tid}: {e}" for tid in ids for e in check_move(store, tid, START, POOL)]
        if errors:
            raise TaskError(f"#{args.id}: release refused, nothing moved:\n" + "\n".join(errors))
        store.release(args.id, "dynamic" if args.dynamic else "static", ids, **plan)
        for tid in ids:
            warn(fire(store, "moved", {"id": tid, "from": START, "to": POOL}))
        text = f"released: {' '.join('#' + str(t) for t in ids)}" if ids else "nothing to release"
        emit(args, ids, text + (f" (chain #{args.id} suspended: `chain {args.id} resume` starts it)"
                                if args.suspended else ""))
    elif c == "chain":
        if args.mode in ("suspend", "resume"):
            root, changed = store.suspend(args.id, args.mode == "suspend")
            on = args.mode == "suspend"
            state = "suspended" if on else "resumed"
            sync = store.syncs().get(root)
            if sync is not None:
                text = (f"chain #{root}: suspended for sync #{sync}; " +
                        ("it stays suspended after the sync" if on else "it resumes when the sync is done"))
            else:
                text = f"chain #{root}: {state}" if changed else f"chain #{root}: already {state if on else 'running'}"
            emit(args, {"root": root, "suspended": on or sync is not None, "changed": changed,
                        **({"sync": sync} if sync is not None else {})}, text)
        elif args.mode == "exclusive":
            exclusive_chain(args, store)
        elif args.mode == "sync":
            sync_chain(args, store)
        elif args.mode == "build":
            r, old, new = store.rebuild(args.id)
            emit(args, {"root": r, "old": old, "build": new},
                 f"chain #{r}: runs on {new}" + ("" if old == new else f" (was {old})"))
        elif args.mode == "synced":
            r, stays = store.synced(args.id)
            emit(args, {"root": r, "suspended": stays},
                 f"chain #{r}: synced, " + (f"stays suspended (`chain {r} resume` continues it)" if stays else "resumed"))
        else:
            if args.keys or args.remove:
                raise TaskError(f"chain ID {args.mode or ''}: takes no keys or --remove (those are for "
                                "`chain ID exclusive`)")
            mode = store.chain(args.id, args.mode)
            held = args.id in store.suspended()
            emit(args, {"root": args.id, "mode": mode, "suspended": held},
                 f"chain #{args.id}: {mode}" + (", suspended" if held else ""))
    elif c == "chains":
        chains = store.chains(args.suspended)
        emit(args, chains, "\n".join(
            f"#{c['root']} {c['mode']}{', suspended' if c['suspended'] else ''}"
            f"{' for sync #' + str(c['sync']) if c['sync'] else ''}: " + " ".join("#" + str(t) for t in c["tasks"])
            for c in chains) or "no chains")
    elif c == "exclusive":
        if store.scope is not None:
            raise TaskError("exclusion keys are listed by the user, not from a task run (`show` has your task's)")
        table = store.exclusion().table()
        emit(args, table, "\n".join(
            f"{k['key']}: " + (f"held by {', '.join(h['name'] for h in k['held_by'])}" if k["held_by"] else "free")
            + (f"; waiting: {' '.join('#' + str(t) for t in k['waiting'])}" if k["waiting"] else "")
            for k in table) or "no exclusion keys")
    elif c == "finding":
        fid = store.finding(args.id, args.text)
        warn(fire(store, "finding", {"id": args.id, "finding": fid}))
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
    elif c == "status":
        from .status import report  # the reporter runs as the person, not as a task run
        print(json.dumps(report(store) if store.exists else [], ensure_ascii=False, indent=1 if args.json else None))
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
        warn(fire(store, "changed", {"id": args.id, "change": c}))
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
        if args.value is None and args.from_file is None and not args.remove:
            raise TaskError("give a VALUE, --from-file FILE or --remove")
        if args.remove:
            value = None
        elif args.from_file is not None:
            value = parse_value(file_text(args.from_file, "--from-file"))
        else:
            value = parse_value(args.value)
        store.field(args.id, args.key, value, args.remove)
    elif c == "section":
        text = (None if args.remove else
                file_text(args.from_file, "--from-file") if args.from_file is not None else read_text(args.text))
        store.section(args.id, args.name, text, args.opens_at, args.append)


def main(api, argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # task texts are any language; a Windows console is not
    argv = list(argv)
    if argv[:1] == ["backlog"] and len(argv) > 1 and argv[1] not in ("add", "close", "reopen", "adopt", "-h", "--help"):
        argv.insert(1, "add")  # `backlog "title"` is `backlog add "title"`
    args = build_parser().parse_args(argv)
    store = None
    try:
        if args.cmd == "status":
            # The person's whole picture, read only. A task run may not ask for it (its scope is what it reads and
            # changes); `show ID` is its view.
            if os.environ.get(SCOPE_ENV):
                raise TaskError("status is the person's whole picture, not a task run's: `show ID` reads one task")
            store = Store(api, readonly=True, scoped=False)
        else:
            store = Store(api)
        return run(args, store)
    except TaskError as e:
        print(f"tasks: {e}", file=sys.stderr)
        return 1
    finally:
        if store is not None:
            store.close()


def help_(api, argv) -> int:
    print(__doc__)
    return 0


# unit.json commands: one function each (the build finds them by name), all through main


def add_(api, argv) -> int:
    return main(api, ['add', *argv])


def spawn_(api, argv) -> int:
    return main(api, ['spawn', *argv])


def backlog_(api, argv) -> int:
    return main(api, ['backlog', *argv])


def show_(api, argv) -> int:
    return main(api, ['show', *argv])


def list_(api, argv) -> int:
    return main(api, ['list', *argv])


def edit_(api, argv) -> int:
    return main(api, ['edit', *argv])


def move_(api, argv) -> int:
    return main(api, ['move', *argv])


def release_(api, argv) -> int:
    return main(api, ['release', *argv])


def chain_(api, argv) -> int:
    return main(api, ['chain', *argv])


def exclusive_(api, argv) -> int:
    return main(api, ['exclusive', *argv])


def chains_(api, argv) -> int:
    return main(api, ['chains', *argv])


def dep_(api, argv) -> int:
    return main(api, ['dep', *argv])


def label_(api, argv) -> int:
    return main(api, ['label', *argv])


def area_(api, argv) -> int:
    return main(api, ['area', *argv])


def field_(api, argv) -> int:
    return main(api, ['field', *argv])


def section_(api, argv) -> int:
    return main(api, ['section', *argv])


def finding_(api, argv) -> int:
    return main(api, ['finding', *argv])


def log_(api, argv) -> int:
    return main(api, ['log', *argv])


def statuses_(api, argv) -> int:
    return main(api, ['statuses', *argv])


def status_(api, argv) -> int:
    return main(api, ['status', *argv])


def export_(api, argv) -> int:
    return main(api, ['export', *argv])


def import_(api, argv) -> int:
    return main(api, ['import', *argv])
