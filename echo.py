"""echo: area/tag knowledge for agents. Run `python echo.py -h`."""
import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from echo_lib import base, changes, records  # noqa: E402
from echo_lib.errors import EchoError  # noqa: E402
from echo_lib.project import Project  # noqa: E402
from echo_lib.validate import validate  # noqa: E402


def _git_root() -> Path:
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if r.returncode != 0:
        raise EchoError("not inside a git repository (use --root)")
    return Path(r.stdout.strip())


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="echo")
    p.add_argument("--root", type=Path, help="project root (default: git toplevel of cwd)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("validate"); s.add_argument("files", nargs="*", type=Path)
    sub.add_parser("build")
    s = sub.add_parser("prompt"); s.add_argument("--area", action="append", required=True); s.add_argument("--tag", action="append", default=[])
    s.add_argument("--no-count", action="store_true", help="do not count this call in stats (reviews, checks)")
    s = sub.add_parser("new"); s.add_argument("area"); s.add_argument("--tag", action="append", default=[])
    s = sub.add_parser("set"); s.add_argument("area"); s.add_argument("text"); s.add_argument("--tag"); s.add_argument("--ref")
    s = sub.add_parser("unset"); s.add_argument("area"); s.add_argument("--tag", required=True); s.add_argument("--ref")
    for kind in ("area", "tag"):
        s = sub.add_parser(kind); s.add_argument("action", choices=["add", "remove"]); s.add_argument("name"); s.add_argument("--ref")

    h = sub.add_parser("hint").add_subparsers(dest="hint_cmd", required=True)
    s = h.add_parser("add"); s.add_argument("--area", action="append", required=True); s.add_argument("--tag", action="append", default=[])
    s.add_argument("--sha"); s.add_argument("text")
    s = h.add_parser("list"); s.add_argument("--all", action="store_true")
    s = h.add_parser("resolve"); s.add_argument("id"); s.add_argument("decision", choices=list(records.DECISIONS)); s.add_argument("comment")

    s = sub.add_parser("request"); s.add_argument("kind", choices=["area", "tag"]); s.add_argument("name"); s.add_argument("reason"); s.add_argument("--sha")
    s = sub.add_parser("stats"); s.add_argument("--low", type=int, help="only sections with at most this many hits")
    s = sub.add_parser("install"); s.add_argument("repo", type=Path)
    return p


def _format_record(r: dict) -> str:
    what = r["name"] if r["kind"] != "hint" else ",".join(r["areas"]) + ("/" + ",".join(r["tags"]) if r["tags"] else "")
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


def run(args) -> int:
    if args.cmd == "install":
        from echo_lib.install import install
        install(Path(__file__).resolve().parent, args.repo)
        return 0
    proj = Project(args.root or _git_root())
    if args.cmd == "validate":
        errs = validate(proj, args.files or None)
        for e in errs:
            print(e)
        return 1 if errs else 0
    if args.cmd == "build":
        base.build(proj)
    elif args.cmd == "prompt":
        sys.stdout.write(base.prompt(proj, args.area, args.tag, count=not args.no_count))
    elif args.cmd == "new":
        print(changes.new_file(proj, args.area, args.tag))
    elif args.cmd == "set":
        changes.set_text(proj, args.area, args.tag, args.text, ref=args.ref)
        print(f"set {args.area}" + (f"/{args.tag}" if args.tag else ""))
    elif args.cmd == "unset":
        changes.unset_text(proj, args.area, args.tag, ref=args.ref)
    elif args.cmd in ("area", "tag"):
        fn = getattr(changes, f"{args.cmd}_{args.action}")
        fn(proj, args.name, ref=args.ref)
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
