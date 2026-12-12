"""catalog: knowledge by area and tag for agents. `python _echo/echo.py run catalog -h`; `echo.py prompt`, `set`,
`hint`, ... are aliases of `run catalog prompt`, ...
"""
import argparse
import contextlib
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]  # _echo/ for echo_lib, scripts/ for catalog_lib

from catalog_lib import base, changes, index, layout, migrate, records, skills  # noqa: E402
from catalog_lib.validate import validate  # noqa: E402
from echo_lib import gitinfo, local, source, triggers  # noqa: E402
from echo_lib.errors import EchoError  # noqa: E402
from echo_lib.project import Project  # noqa: E402


LOCAL_HELP = "in echo's own source repo: a fact about this repository only (a rule for agents working on echo goes into bundles/)"


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="echo")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("validate"); s.add_argument("files", nargs="*", type=Path)
    sub.add_parser("build")
    sub.add_parser("index", help="print the index of areas, tags and skills; link it from CLAUDE.md / AGENTS.md "
                   "(private mode: CLAUDE.local.md)")
    s = sub.add_parser("hook", help="the agent's hook: `session` prints the index; nothing when "
                       "ECHO_AGENT_JOB=tool"); s.add_argument("event", choices=["session"])
    sub.add_parser("layout", help="move the old shared files of _echo/ into files of their own; after a merge, "
                   "resolve the conflicts they give")
    sub.add_parser("migrate", help="list what the project must change for echo; exit 1 if anything")
    s = sub.add_parser("prompt"); s.add_argument("--area", action="append", default=[]); s.add_argument("--tag", action="append", default=[])
    s.add_argument("--no-count", action="store_true", help="do not count this call in stats (reviews, checks)")
    s = sub.add_parser("new"); s.add_argument("area"); s.add_argument("--tag", action="append", default=[]); s.add_argument("--file")
    s = sub.add_parser("set"); s.add_argument("area"); s.add_argument("text"); s.add_argument("--tag"); s.add_argument("--ref"); s.add_argument("--file")
    s.add_argument("--local", action="store_true", help=LOCAL_HELP)
    s = sub.add_parser("unset"); s.add_argument("area"); s.add_argument("--tag", required=True); s.add_argument("--ref"); s.add_argument("--file")

    h = sub.add_parser("hint").add_subparsers(dest="hint_cmd", required=True)
    s = h.add_parser("add"); s.add_argument("--area", action="append", default=[]); s.add_argument("--tag", action="append", default=[])
    s.add_argument("--sha"); s.add_argument("text")
    s = h.add_parser("list"); s.add_argument("--all", action="store_true")
    s = h.add_parser("resolve", help="reject a record; a record is applied only by the change made with --ref <id>")
    s.add_argument("id"); s.add_argument("decision", choices=["rejected"]); s.add_argument("comment")

    s = sub.add_parser("request"); s.add_argument("kind", choices=["area", "tag"]); s.add_argument("name"); s.add_argument("reason"); s.add_argument("--sha")
    s = sub.add_parser("search", help="knowledge for one or two words, best first"); s.add_argument("words", nargs="+")
    s.add_argument("--no-count", action="store_true", help="do not count this call in stats")
    s = sub.add_parser("keys", help="write search keys for changed knowledge with a cheap model (agents bundle)")
    s.add_argument("--all", action="store_true", help="every section, not only the changed ones")
    s.add_argument("--backend", default="claude"); s.add_argument("--model", default="haiku")
    s.add_argument("--parallel", type=int, default=8)
    s = sub.add_parser("stats"); s.add_argument("--low", type=int, help="only sections with at most this many hits")

    k = sub.add_parser("skill", help="skills in the catalog: _echo/skills/NAME/, bound to areas and tags").add_subparsers(
        dest="skill_cmd", required=True)
    s = k.add_parser("add", help="copy a skill folder (with SKILL.md) into the catalog"); s.add_argument("path", type=Path)
    s = k.add_parser("remove"); s.add_argument("name")
    for name in ("bind", "unbind"):
        s = k.add_parser(name, help="`prompt` lists the skill for this area and tag (* = any)"); s.add_argument("name")
        s.add_argument("--area", default="*"); s.add_argument("--tag", default="*")
    k.add_parser("list")

    s = sub.add_parser("dictionary-changed", help="echo:dictionary-changed: an area or tag changed")
    s.add_argument("kind", choices=["area", "tag"]); s.add_argument("action"); s.add_argument("name"); s.add_argument("--ref")
    sub.add_parser("bundles-changed", help="echo:bundles-changed: a bundle was installed, upgraded or removed")
    return p


def _payload() -> dict:
    """The JSON an agent sends its hook on stdin; {} when run by hand or unreadable."""
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace") or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _format_record(r: dict) -> str:
    what = ",".join(r["areas"]) + ("/" + ",".join(r["tags"]) if r["tags"] else "") if r["kind"] == "hint" else r["name"]
    text = " ".join(r["text"].split())
    if len(text) > 80:
        text = f"{text[:80]}... (full text: _echo/hints/{r['id']}.json)"
    return f"{r['id']}  {r['kind']}  {r['status']}  {r['sha'][:8]}  {what}  {text}"


def _section(x: dict) -> str:
    return x["area"] if x["tag"] is None else f"{x['area']}/{x['tag']}"


def _print_stats(s: dict, low: int | None) -> None:
    print(f"calls: {s['calls']}")
    print("sections (hits ascending):")
    for x in s["sections"]:
        if low is None or x["hits"] <= low:
            print(f"  {x['hits']}  {_section(x)}" + ("  never" if x["hits"] == 0 else ""))
    print("requested, no text:")
    for x in s["missing"]:
        print(f"  {x['hits']}  {_section(x)}")
    q = s["searches"]
    if not q["calls"]:
        return
    print(f"searches: {q['calls']}; sections with stale search keys: {q['stale_keys']} (run `keys`)")
    print("searches that found nothing:")
    for text, n in q["nothing"]:
        print(f"  {n}  {text}")
    print("most frequent searches:")
    for text, n in q["top"]:
        print(f"  {n}  {text}")
    print("sections no search found:")
    for x in q["never"]:
        print(f"  {_section(x)}")


def _skill(proj, args) -> None:
    if args.skill_cmd == "add":
        print(f"added {skills.add(proj, args.path)}")
    elif args.skill_cmd == "remove":
        skills.remove(proj, args.name)
        print(f"removed {args.name}")
    elif args.skill_cmd in ("bind", "unbind"):
        bd = skills.Binding(args.name, args.area, args.tag)
        done = getattr(skills, args.skill_cmd)(proj, bd)
        print(("" if done else "unchanged: ") + f"{args.skill_cmd} {bd.line()}")
    else:
        bound = skills.load(proj)
        for name in skills.names(proj):
            where = ", ".join(f"{b.area}/{b.tag}" for b in bound if b.skill == name) or "not bound"
            print(f"{name}  [{where}]  {skills.description(proj, name)}")


def _slots():
    """echo_lib.slots, or None on a core that predates it."""
    try:
        from echo_lib import slots
        return slots
    except ImportError:
        return None


@contextlib.contextmanager
def _write_guard(proj):
    """A knowledge write holds the guard of the slot its checkout is in, and refuses when the slot no longer holds the
    reservation the write was queued for (ECHO_SLOT_EXPECT). An interactive write in a free slot is allowed but binds
    nothing. On a core without echo_lib.slots a slot write is refused: an old release cannot see the guard."""
    slots = _slots()
    if slots is None:
        top = gitinfo.worktree(proj.root)
        if top.name.isdigit() and top.parent.name.endswith(".slots"):
            raise EchoError("a write in a slot needs echo_lib.slots: `python echo.py install <project>` first")
        yield
        return
    try:
        with slots.write_guard(proj.root, os.environ.get(slots.EXPECT_ENV) or None):
            yield
    except (slots.Stale, slots.Unverifiable) as e:
        raise EchoError(str(e)) from None


def run(proj, args) -> int:
    if args.cmd == "validate":
        errs = validate(proj, args.files or None)
        for e in errs:
            print(e)
        return 1 if errs else 0
    if args.cmd == "migrate":
        lines = migrate.report(proj)
        print("\n".join(lines) if lines else "nothing to migrate")
        return 1 if lines else 0
    if args.cmd == "build":
        base.build(proj)
    elif args.cmd == "index":
        local.ensure_links(proj)
        sys.stdout.write(index.render(proj))
    elif args.cmd == "hook":
        sys.stdout.write(index.hook(proj, args.event, _payload()))
    elif args.cmd == "layout":
        done, conflicts = layout.run(proj)
        base.build(proj)
        print("moved: " + (", ".join(done) or "nothing"))
        if conflicts:
            print("both sides changed these sections; fix the conflict markers, then `git add` them:\n"
                  + "".join(f"- {c}\n" for c in conflicts), end="")
            return 1
    elif args.cmd == "prompt":
        sys.stdout.write(base.prompt(proj, args.area, args.tag, count=not args.no_count))
        try:
            missing = triggers.missing_hooks(proj)
        except EchoError:
            missing = []
        if missing:
            print(f"echo: git hooks not installed ({', '.join(missing)}): run `python _echo/echo.py trigger install`",
                  file=sys.stderr)
    elif args.cmd == "new":
        with _write_guard(proj):
            for path in changes.new_file(proj, args.area, args.tag, args.file):
                print(path)
    elif args.cmd == "set":
        text = source.text_for(proj.root, args.text, args.local)
        with _write_guard(proj):
            changes.set_text(proj, args.area, args.tag, text, ref=args.ref, file=args.file)
        print(f"set {args.area}" + (f"/{args.tag}" if args.tag else ""))
    elif args.cmd == "unset":
        with _write_guard(proj):
            changes.unset_text(proj, args.area, args.tag, ref=args.ref, file=args.file)
    elif args.cmd == "skill":
        _skill(proj, args)
    elif args.cmd == "hint":
        if args.hint_cmd == "add":
            print(records.add_hint(proj, args.area, args.tag, args.text, sha=args.sha)["id"])
        elif args.hint_cmd == "list":
            for r in records.list_records(proj, all_=args.all):
                print(_format_record(r))
        else:
            records.resolve(proj, args.id, args.decision, args.comment)
            print(f"{args.id} {args.decision}")
    elif args.cmd == "search":
        from catalog_lib.search import search
        if len(args.words) > 2:
            raise EchoError("search takes one or two words")
        sys.stdout.write(search(proj, args.words, count=not args.no_count))
    elif args.cmd == "keys":
        from catalog_lib.search import make_keys
        r = make_keys(proj, args.all, args.backend, args.model, args.parallel)
        print(f"keys made: {r['made']}, failed: {r['failed']}, sections left without fresh keys: {r['stale']}")
        return 1 if r["failed"] else 0
    elif args.cmd == "stats":
        from catalog_lib.stats import stats
        _print_stats(stats(proj), args.low)
    elif args.cmd == "request":
        print(records.add_request(proj, args.kind, args.name, args.reason, sha=args.sha)["id"])
    elif args.cmd == "dictionary-changed":
        changes.on_dictionary(proj, args.kind, args.action, args.name, args.ref)
    elif args.cmd == "bundles-changed":
        base.build(proj)
    return 0


def _project_root() -> Path:
    """The project this catalog serves. A core with `project_root` decides it (ECHO_PROJECT, the cwd when it is an
    echo project, else the git toplevel). An older core (no `project_root`, no ECHO_PROJECT handoff) still starts
    this script in the project's root with --root: take the cwd when it is an echo project, else its worktree."""
    if hasattr(gitinfo, "project_root"):
        return gitinfo.project_root()
    cwd = Path.cwd()
    return cwd.resolve() if (cwd / "_echo" / "echo.py").exists() else gitinfo.worktree()


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    args = _parser().parse_args(argv)
    if not hasattr(gitinfo, "worktree"):  # a bundle newer than the core: say what to do, never a traceback
        print("echo's core is older than this bundle: `python echo.py install <project>` first, then "
              "`python _echo/echo.py bundle upgrade`", file=sys.stderr)
        return 1
    try:
        # a slot's knowledge is the slot's, an explicit --root (nested in another repository) is the project it
        # names, and a direct call from a subdirectory is the git toplevel. A stale ECHO_PROJECT is ignored.
        return run(Project(_project_root()), args)
    except EchoError as e:
        print(f"echo: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
