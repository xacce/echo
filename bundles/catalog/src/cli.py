"""catalog commands: python _echo/client/echo.py catalog <command> [args]."""
import argparse
import json

from . import index as index_mod, local, records, search as search_mod, skills as skills_mod, stats as stats_mod
from .catalog import Catalog


def _parse(cmd: str, argv, build) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog=f"catalog {cmd}")
    build(ap)
    return ap.parse_args(argv)


def _area_tag(ap, many: bool) -> None:
    if many:
        ap.add_argument("--area", action="append", default=[])
        ap.add_argument("--tag", action="append", default=[])
    else:
        ap.add_argument("area", help="an area, or * for any area")
        ap.add_argument("--tag", help="the tag's text; without it the area's common text")


def index(api, argv) -> int:
    def b(ap):
        ap.add_argument("--context", action="store_true",
                        help="print nothing when the set has no areas or tags to pick from (agents:context)")
    a = _parse("index", argv, b)
    print(index_mod.text(api, a.context), end="")
    return 0


def prompt(api, argv) -> int:
    def b(ap):
        _area_tag(ap, True)
        ap.add_argument("--no-count", action="store_true", help="do not count this call in stats (reviews, checks)")
    a = _parse("prompt", argv, b)
    text, served, missing = Catalog(api).prompt(a.area, a.tag)
    if not a.no_count:
        stats_mod.log_prompt(api, a.area, a.tag, served, missing)
    print(text, end="")
    return 0


def search(api, argv) -> int:
    def b(ap):
        ap.add_argument("words", nargs="+")
        ap.add_argument("--no-count", action="store_true", help="do not count this call in stats")
    a = _parse("search", argv, b)
    cat = Catalog(api)
    hits, weak, scored = search_mod.find(api, cat, a.words)
    if not a.no_count:
        stats_mod.log_search(api, a.words, scored)
    print(search_mod.render(cat, a.words, hits, weak), end="")
    return 0


def _write_args(ap) -> None:
    ap.add_argument("--ref", help="the hint or request this change applies")
    ap.add_argument("--file", help="a file under _echo/local/knowledge/ (default: the section's own file)")


def set_(api, argv) -> int:
    def b(ap):
        _area_tag(ap, False)
        ap.add_argument("text")
        _write_args(ap)
    a = _parse("set", argv, b)
    p = local.set_text(api, Catalog(api), a.area, a.tag, a.text, a.ref, a.file)
    print(p.relative_to(api.project.root).as_posix())
    return 0


def unset(api, argv) -> int:
    def b(ap):
        _area_tag(ap, False)
        _write_args(ap)
    a = _parse("unset", argv, b)
    p = local.unset_text(api, Catalog(api), a.area, a.tag, a.ref, a.file)
    print(p.relative_to(api.project.root).as_posix())
    return 0


def _dictionary(kind: str):
    def command(api, argv) -> int:
        def b(ap):
            sub = ap.add_subparsers(dest="op", required=True)
            for op in ("add", "describe"):
                s = sub.add_parser(op)
                s.add_argument("name")
                s.add_argument("description")
                s.add_argument("--ref")
            s = sub.add_parser("remove", help=f"the project's own {kind}" + (" and its subtree" if kind == "area" else ""))
            s.add_argument("name")
            s.add_argument("--ref")
        a = _parse(kind, argv, b)
        cat = Catalog(api)
        if a.op == "remove":
            print("removed: " + ", ".join(local.remove(api, cat, kind, a.name, a.ref)))
        else:
            getattr(local, a.op)(api, cat, kind, a.name, a.description, a.ref)
        return 0
    return command


area = _dictionary("area")
tag = _dictionary("tag")


def _show(r: dict) -> str:
    where = " ".join([*(f"area:{x}" for x in r["areas"]), *(f"tag:{x}" for x in r["tags"])])
    head = f"{r['kind']} {r['name']}" if r["name"] else f"hint {where}"
    return f"{r['id']}  [{r['status']}]  {head}\n    {r['text']}"


def hint(api, argv) -> int:
    def b(ap):
        sub = ap.add_subparsers(dest="op", required=True)
        s = sub.add_parser("add")
        _area_tag(s, True)
        s.add_argument("--sha", help="the commit the hint is about (default: HEAD)")
        s.add_argument("text")
        s = sub.add_parser("list")
        s.add_argument("--all", action="store_true", help="resolved records too")
        s = sub.add_parser("resolve", help="reject a record; a record is applied only by the change made with --ref")
        s.add_argument("id")
        s.add_argument("decision", choices=["rejected"])
        s.add_argument("comment")
    a = _parse("hint", argv, b)
    if a.op == "add":
        print(records.add_hint(api, Catalog(api), a.area, a.tag, a.text, a.sha)["id"])
    elif a.op == "list":
        print("\n".join(_show(r) for r in records.listing(api, a.all)) or "no open records")
    else:
        records.resolve(api, a.id, a.decision, a.comment)
    return 0


def request(api, argv) -> int:
    def b(ap):
        ap.add_argument("kind", choices=["area", "tag"])
        ap.add_argument("name")
        ap.add_argument("reason")
        ap.add_argument("--sha")
    a = _parse("request", argv, b)
    print(records.add_request(api, Catalog(api), a.kind, a.name, a.reason, a.sha)["id"])
    return 0


def stats(api, argv) -> int:
    def b(ap):
        ap.add_argument("--low", type=int, help="only sections with at most this many hits")
        ap.add_argument("--json", action="store_true")
    a = _parse("stats", argv, b)
    s = stats_mod.stats(api, Catalog(api))
    if a.low is not None:
        s["sections"] = [x for x in s["sections"] if x["hits"] <= a.low]
    if a.json:
        print(json.dumps(s, ensure_ascii=False, indent=1))
        return 0
    out = [f"prompt calls: {s['calls']}", "sections (hits, lowest first):"]
    out += [f"  {x['hits']:>5}  {x['area']} / {x['tag'] or 'common'}" for x in s["sections"]]
    if s["missing"]:
        out.append("asked for, no text:")
        out += [f"  {x['hits']:>5}  {x['area']} / {x['tag']}" for x in s["missing"]]
    q = s["searches"]
    out.append(f"searches: {q['calls']}, stale keys: {q['stale_keys']}")
    out += [f"  nothing found: {n}x {w}" for w, n in q["nothing"]]
    print("\n".join(out))
    return 0


def keys(api, argv) -> int:
    def b(ap):
        ap.add_argument("--all", action="store_true", help="every section, not only the changed ones")
        ap.add_argument("--agent-tag", dest="agent_tags", action="append", default=[])
        ap.add_argument("--model-tag", default="text")
        ap.add_argument("--parallel", type=int, default=8)
    a = _parse("keys", argv, b)
    r = search_mod.make_keys(api, Catalog(api), a.all, a.agent_tags, a.model_tag, a.parallel)
    print(json.dumps(r))
    return 1 if r["failed"] else 0


def skills(api, argv) -> int:
    _parse("skills", argv, lambda ap: None)
    print("\n".join(skills_mod.listing(api)) or "no skills")
    return 0
