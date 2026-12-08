"""echo: area/tag knowledge for agents. Run `python echo.py -h`."""
import argparse
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from echo_lib import base, bundles, changes, history, index, local, migrate, records, skills, triggers, versions  # noqa: E402
from echo_lib import gitinfo  # noqa: E402
from echo_lib.errors import EchoError  # noqa: E402
from echo_lib.project import Project  # noqa: E402
from echo_lib.validate import validate  # noqa: E402


def _git_root() -> Path:
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if r.returncode != 0:
        raise EchoError("not inside a git repository (use --root)")
    return Path(r.stdout.strip())


def _mode_flags(s) -> None:
    g = s.add_mutually_exclusive_group()
    g.add_argument("--keep", dest="mode", action="store_const", const="keep", help="on conflict keep the project's version")
    g.add_argument("--take", dest="mode", action="store_const", const="take", help="on conflict take the bundle's version")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="echo")
    p.add_argument("--root", type=Path, help="project root (default: git toplevel of cwd)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("validate"); s.add_argument("files", nargs="*", type=Path)
    sub.add_parser("build")
    sub.add_parser("index", help="rebuild _echo/index.md and link it from CLAUDE.md / AGENTS.md "
                   "(private mode: CLAUDE.local.md)")
    sub.add_parser("migrate", help="list what the project must change for echo; exit 1 if anything")
    sub.add_parser("version", help="installed echo version and the version the project has migrated to")
    s = sub.add_parser("migrations", help="print the pending echo migrations; exit 1 if any")
    s.add_argument("action", nargs="?", choices=["done"], help="mark them applied")
    s = sub.add_parser("prompt"); s.add_argument("--area", action="append", default=[]); s.add_argument("--tag", action="append", default=[])
    s.add_argument("--no-count", action="store_true", help="do not count this call in stats (reviews, checks)")
    s = sub.add_parser("new"); s.add_argument("area"); s.add_argument("--tag", action="append", default=[])
    s = sub.add_parser("set"); s.add_argument("area"); s.add_argument("text"); s.add_argument("--tag"); s.add_argument("--ref")
    s = sub.add_parser("unset"); s.add_argument("area"); s.add_argument("--tag", required=True); s.add_argument("--ref")
    for kind in ("area", "tag"):
        s = sub.add_parser(kind); s.add_argument("action", choices=["add", "remove", "describe"]); s.add_argument("name")
        s.add_argument("description", nargs="?", help=f"why an agent would take this {kind}, <= 50 chars"); s.add_argument("--ref")

    h = sub.add_parser("hint").add_subparsers(dest="hint_cmd", required=True)
    s = h.add_parser("add"); s.add_argument("--area", action="append", default=[]); s.add_argument("--tag", action="append", default=[])
    s.add_argument("--sha"); s.add_argument("text")
    s = h.add_parser("list"); s.add_argument("--all", action="store_true")
    s = h.add_parser("resolve"); s.add_argument("id"); s.add_argument("decision", choices=list(records.DECISIONS)); s.add_argument("comment")

    s = sub.add_parser("request"); s.add_argument("kind", choices=["area", "tag"]); s.add_argument("name"); s.add_argument("reason"); s.add_argument("--sha")
    s = sub.add_parser("stats"); s.add_argument("--low", type=int, help="only sections with at most this many hits")
    s = sub.add_parser("install"); s.add_argument("repo", type=Path); s.add_argument("--bundle", action="append", default=[])
    s.add_argument("--private", action="store_true", help="only you use echo in this repo: the team's files and "
                   "agents never see it")
    s = sub.add_parser("local", help="private mode: write this worktree's CLAUDE.local.md link and agent skills")
    s.add_argument("args", nargs=argparse.REMAINDER, help="git:post-checkout args; a file checkout (flag 0) is skipped")

    t = sub.add_parser("trigger").add_subparsers(dest="trigger_cmd", required=True)
    for name in ("add", "remove"):
        s = t.add_parser(name); s.add_argument("trigger"); s.add_argument("script", help="path inside _echo/, e.g. checks/x.py")
        s.add_argument("args", nargs=argparse.REMAINDER)
    t.add_parser("list")
    t.add_parser("install", help="write git hook stubs for the triggers in _echo/triggers.txt")
    s = t.add_parser("run"); s.add_argument("trigger"); s.add_argument("args", nargs=argparse.REMAINDER)

    b = sub.add_parser("bundle").add_subparsers(dest="bundle_cmd", required=True)
    b.add_parser("list")
    b.add_parser("validate", help="check the bundle sources")
    s = b.add_parser("install"); s.add_argument("name"); _mode_flags(s)
    s = b.add_parser("upgrade"); s.add_argument("names", nargs="*"); _mode_flags(s)
    s = b.add_parser("remove"); s.add_argument("name"); _mode_flags(s)

    k = sub.add_parser("skill", help="skills in the catalog: _echo/skills/NAME/, bound to areas and tags").add_subparsers(
        dest="skill_cmd", required=True)
    s = k.add_parser("add", help="copy a skill folder (with SKILL.md) into the catalog"); s.add_argument("path", type=Path)
    s = k.add_parser("remove"); s.add_argument("name")
    for name in ("bind", "unbind"):
        s = k.add_parser(name, help="`prompt` lists the skill for this area and tag (* = any)"); s.add_argument("name")
        s.add_argument("--area", default="*"); s.add_argument("--tag", default="*")
    k.add_parser("list")
    s = sub.add_parser("run", help="run _echo/scripts/NAME.py"); s.add_argument("name"); s.add_argument("args", nargs=argparse.REMAINDER)
    return p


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


def _rest(args: list[str]) -> list[str]:
    return args[1:] if args[:1] == ["--"] else args


def _dictionary(proj, args) -> None:
    if args.action == "remove":
        getattr(changes, f"{args.cmd}_remove")(proj, args.name, ref=args.ref)
        return
    if not args.description:
        raise EchoError(f"{args.cmd} {args.action} needs a description (<= 50 chars)")
    if args.action == "add":
        getattr(changes, f"{args.cmd}_add")(proj, args.name, args.description, ref=args.ref)
    else:
        changes.describe(proj, args.cmd, args.name, args.description, ref=args.ref)


def _trigger(proj, args) -> int:
    if args.trigger_cmd in ("add", "remove"):
        bd = triggers.Binding(args.trigger, args.script, tuple(_rest(args.args)))
        done = getattr(triggers, args.trigger_cmd)(proj, bd)
        print(("" if done else "unchanged: ") + f"{args.trigger_cmd} {bd.line()}")
        if done and args.trigger_cmd == "add":
            triggers.install_hooks(proj)
    elif args.trigger_cmd == "list":
        for bd in triggers.load(proj):
            print(bd.line())
    elif args.trigger_cmd == "install":
        print("hooks: " + (", ".join(triggers.install_hooks(proj)) or "(none)"))
    else:
        stdin = b"" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.buffer.read()
        errors = triggers.run(proj, args.trigger, _rest(args.args), stdin)
        for e in errors:
            print(f"FAIL {e}\n")
        if errors:
            print(f"echo: {len(errors)} check(s) failed on {args.trigger}")
            return 1
    return 0


def _bundle(proj, args) -> int:
    src = bundles.source_dir()
    if args.bundle_cmd == "list":
        lines = bundles.status(proj, src)
    elif args.bundle_cmd == "validate":
        lines = bundles.validate(src)
        for line in lines:
            print(line)
        return 1 if lines else 0
    elif args.bundle_cmd == "install":
        lines = bundles.install(proj, src, args.name, args.mode)
    elif args.bundle_cmd == "upgrade":
        lines = bundles.upgrade(proj, src, args.names or None, args.mode)
    else:
        lines = bundles.remove(proj, args.name, args.mode)
    for line in lines:
        print(line)
    return 0


def _migrations(proj, args) -> int:
    files = versions.pending(proj)
    if args.action == "done":
        old, new = versions.migrated(proj), versions.installed(proj)
        versions.set_migrated(proj, new)
        history.append_event(proj, "migrated", gitinfo.head_sha_or_none(proj.root), old=old, new=new)
        print(f"migrated to {new}")
        return 0
    if not files:
        print("no pending migrations")
        return 0
    print(f"Apply in order, then run `python _echo/echo.py migrations done` (echo {versions.migrated(proj)} -> "
          f"{versions.installed(proj)}):")
    for f in files:
        text = f.read_text(encoding="utf-8-sig").split("\n", 1)[1].strip()
        print(f"\n## {f.parent.name}/{f.name}\n{text}")
    return 1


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


def _run_script(proj, args) -> int:
    path = proj.scripts_dir / f"{args.name}.py"
    if not path.exists():
        raise EchoError(f"no script _echo/scripts/{args.name}.py")
    env = {**os.environ, "ECHO_ROOT": str(proj.root)}
    return subprocess.run([sys.executable, str(path), *_rest(args.args)], env=env).returncode


def run(args) -> int:
    if args.cmd == "install":
        from echo_lib.install import install
        for line in install(Path(__file__).resolve().parent, args.repo, args.bundle, args.private):
            print(line)
        return 0
    proj = Project(args.root or _git_root())
    if args.cmd == "validate":
        errs = validate(proj, args.files or None)
        for e in errs:
            print(e)
        return 1 if errs else 0
    if args.cmd == "migrate":
        lines = migrate.report(proj)
        print("\n".join(lines) if lines else "nothing to migrate")
        return 1 if lines else 0
    if args.cmd == "migrations":
        return _migrations(proj, args)
    if args.cmd == "trigger":
        return _trigger(proj, args)
    if args.cmd == "bundle":
        return _bundle(proj, args)
    if args.cmd == "run":
        return _run_script(proj, args)
    if args.cmd == "local":
        if _rest(args.args)[2:3] == ["0"]:
            return 0
        for f in local.ensure(proj):
            print(f"wrote {f}")
        return 0
    if args.cmd == "build":
        base.build(proj)
    elif args.cmd == "index":
        index.write(proj)
    elif args.cmd == "version":
        print(f"echo {versions.installed(proj) or '?'}, migrated to {versions.migrated(proj) or '?'}")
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
        print(changes.new_file(proj, args.area, args.tag))
    elif args.cmd == "set":
        changes.set_text(proj, args.area, args.tag, args.text, ref=args.ref)
        print(f"set {args.area}" + (f"/{args.tag}" if args.tag else ""))
    elif args.cmd == "unset":
        changes.unset_text(proj, args.area, args.tag, ref=args.ref)
    elif args.cmd in ("area", "tag"):
        _dictionary(proj, args)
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
    elif args.cmd == "stats":
        from echo_lib.stats import stats
        _print_stats(stats(proj), args.low)
    elif args.cmd == "request":
        print(records.add_request(proj, args.kind, args.name, args.reason, sha=args.sha)["id"])
    return 0


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    args = _parser().parse_args(argv)
    try:
        return run(args)
    except EchoError as e:
        print(f"echo: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
