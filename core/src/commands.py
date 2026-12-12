"""Core commands and the dispatch of unit commands (spec/api.md)."""
import json
import sys
from pathlib import Path

from . import build, sets, units
from .api import Api
from .errors import EchoError
from .stores import write_atomic

STDIN_HOOKS = ("pre-push", "post-rewrite")
USAGE = """usage: python _echo/client/echo.py <unit> <command> [args]
       python _echo/client/echo.py [--from <tree>] <core command> [args]
core commands: context, explain <unit:point>, new <unit:point|unit> <name> [--dir D], where <unit:id|unit command>,
               check, sync, test [unit ...], release [--version X.Y.Z], git-hook <hook> [args],
               import <echo 1 _echo/> (echo-install import runs it)"""


def dispatch(rt, argv: list[str]) -> int | None:
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(USAGE)
        return 0
    cmd, rest = argv[0], argv[1:]
    core = CORE.get(cmd)
    if core is not None:
        return core(rt, rest)
    u = rt.by.get(cmd)
    if u is None:
        raise EchoError(f"no unit or core command {cmd!r}; `context` lists them")
    if not rest:
        names = ", ".join(sorted(u.commands)) or "none"
        raise EchoError(f"{cmd}: name a command ({names})")
    handler = u.commands.get(rest[0])
    if handler is None:
        raise EchoError(f"{cmd} has no command {rest[0]!r} ({', '.join(sorted(u.commands)) or 'none'})")
    return rt.handler(u, handler)(Api(rt, u.name), rest[1:])


# context, explain, where ------------------------------------------------------------------------------------------

def context(rt, argv) -> int:
    want_json = "--json" in argv
    doc = {
        "set": rt.set_hash,
        "units": [{"name": u.name, "api": u.contract, "from": u.origin, "description": u.data["description"],
                   "commands": sorted(u.commands)} for u in rt.members],
        "points": [{"point": f"{u.name}:{p}", "mode": s["mode"], "description": s["description"],
                    **({"dir": s["dir"]} if s.get("dir") else {})}
                   for u in rt.members for p, s in sorted(u.points.items())],
        "local": str(rt.root / "_echo" / "local"),
    }
    if want_json:
        print(json.dumps(doc, indent=1))
        return 0
    print(f"set {rt.set_hash[:12]}")
    print("units:")
    for x in doc["units"]:
        cmds = f" — commands: {', '.join(x['commands'])}" if x["commands"] else ""
        print(f"  {x['name']} (api {x['api']}, {x['from']}): {x['description']}{cmds}")
    print("points (extend them from _echo/local/; `explain <point>` shows how):")
    for x in doc["points"]:
        d = f", files in <unit>/{x['dir']}/" if x.get("dir") else ""
        print(f"  {x['point']} [{x['mode']}{d}]: {x['description']}")
    print(f"the project's own unit: {doc['local']} (unit.json: requires, configure, contrib, disable, override)")
    return 0


def explain(rt, argv) -> int:
    if len(argv) != 1:
        raise EchoError("usage: explain <unit:point>")
    owner, spec = rt.point_spec(argv[0])
    print(f"{argv[0]} — {spec['description']}")
    print(f"mode: {spec['mode']}" + (", collects every refusal" if spec.get("collect") else ""))
    if spec.get("dir"):
        print(f"files: every unit's {spec['dir']}/ directory; local: _echo/local/{spec['dir']}/")
    for key in ("schema", "result"):
        if key in spec:
            print(f"{key}: {json.dumps(spec[key])}")
    example = {"data": '{"id": "my-value", "value": ...}', "call": '{"id": "my-hook", "run": "module:function"}',
               "veto": '{"id": "my-check", "run": "module:function"}  # raise api.Refuse("why") to refuse',
               "provide": '{"id": "my-provider", "run": "module:function"}'}[spec["mode"]]
    if not spec.get("dir"):
        print(f'contribute (unit.json): "contrib": {{"{argv[0]}": [{example}]}}')
    found = rt.files(argv[0]) if spec.get("dir") else [(c, None) for c, _, _ in rt.effective(argv[0])]
    print("contributions now:" if found else "no contributions now")
    for cid, path in found:
        print(f"  {cid}" + (f"  {path}" if path else ""))
    return 0


def where(rt, argv) -> int:
    if not argv:
        raise EchoError("usage: where <unit:id> | where <unit> <command>")
    if len(argv) == 2:
        u = rt.by.get(argv[0])
        if u is None or argv[1] not in u.commands:
            raise EchoError(f"no command {argv[0]} {argv[1]}")
        _print_where(rt, u, u.commands[argv[1]])
        return 0
    cid = argv[0]
    for u in rt.members:
        for target, items in u.contrib.items():
            for c in items:
                if f"{u.name}:{c['id']}" == cid:
                    print(f"{cid} -> {target}")
                    if "run" in c:
                        eff = next((x for x in rt.effective(target) if x[0] == cid), None)
                        if eff is None:
                            print("  disabled by local")
                        else:
                            if eff[1] is not u:
                                print("  overridden by local")
                            _print_where(rt, eff[1], eff[2]["run"])
                    return 0
    owner, _, rel = cid.partition(":")
    if "/" in rel:
        for d, point in sets.point_dirs(rt.members).items():
            for fid, path in rt.files(point):
                if fid == cid:
                    print(f"{cid} -> {point}\n  file: {path}")
                    return 0
    raise EchoError(f"nothing named {cid} in this set")


def _print_where(rt, u, handler: str) -> None:
    src = rt.handler_source(u, handler)
    print(f"  unit {u.name} ({u.origin}, {u.hash[:12] or 'source'})")
    print(f"  handler {handler}" + (f" in {src}" if src else ""))
    if u.origin.startswith("tree:") and src is not None:
        tree = Path(u.origin[5:])
        print(f"  built from {tree}")


# check -----------------------------------------------------------------------------------------------------------

def check(rt, argv) -> int:
    """Everything `echo check` covers: the set (already held when it loaded), local's code and overrides, then
    every check contributed to core:check."""
    local = rt.by.get("local")
    if local is not None:
        build.check_imports(local, rt.by)
        build.check_handlers(local)
    for u in rt.members:
        for target in u.contrib:
            rt.effective(target)  # stale overrides refuse here
    for d, point in sets.point_dirs(rt.members).items():
        rt.files(point)
    unknown = [n for n in argv if n not in rt.by]
    if unknown:
        raise EchoError(f"check: no unit {', '.join(unknown)} in this set")
    Api(rt, "core").point("core:check").veto({}, units=list(argv) or None)
    print("check: ok")
    return 0


# new ---------------------------------------------------------------------------------------------------------------

def new(rt, argv) -> int:
    args = list(argv)
    target_dir = rt.root / "_echo" / "local"
    if "--dir" in args:
        i = args.index("--dir")
        target_dir = Path(args[i + 1]).resolve()
        del args[i:i + 2]
    if len(args) != 2:
        raise EchoError("usage: new unit <name> --dir <path> | new <unit:point> <name> [--dir <unit source>]")
    what, name = args
    if what == "unit":
        return _new_unit(target_dir, name)
    owner, spec = rt.point_spec(what)
    unit_json = target_dir / "unit.json"
    if not unit_json.is_file():
        raise EchoError(f"{target_dir}: no unit.json (create the unit first: new unit <name> --dir <path>)")
    data = json.loads(unit_json.read_text(encoding="utf-8"))
    if spec.get("dir"):
        f = target_dir / spec["dir"] / f"{name}.md"
        f.parent.mkdir(parents=True, exist_ok=True)
        if not f.exists():
            f.write_text(f"# {name}\n", encoding="utf-8", newline="\n")
        print(f"created {f}")
        return 0
    module = name.replace("-", "_")
    entry = {"id": name}
    if spec["mode"] == "data":
        entry["value"] = None
    else:
        entry["run"] = f"{module}:run"
        src = target_dir / "src" / f"{module}.py"
        if not src.exists():
            src.parent.mkdir(parents=True, exist_ok=True)
            body = {"call": "    return None\n", "provide": "    return None\n",
                    "veto": "    # raise api.Refuse(\"why\") to refuse\n    return None\n"}[spec["mode"]]
            src.write_text(f'"""{what}: {name}."""\n\n\ndef run(api, payload):\n{body}', encoding="utf-8",
                           newline="\n")
            print(f"created {src}")
    if owner.name != data["name"] and owner.name not in data.get("requires", {}) and owner.name != "core" \
            and data["name"] != "local":
        data.setdefault("requires", {})[owner.name] = f">={owner.contract}"
    data.setdefault("contrib", {}).setdefault(what, []).append(entry)
    unit_json.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"added {data['name']}:{name} to {what} in {unit_json}")
    return 0


def _new_unit(target_dir: Path, name: str) -> int:
    if (target_dir / "unit.json").exists():
        raise EchoError(f"{target_dir}: already a unit")
    data = {"name": name, "description": f"{name}.", "api": 1}
    units.check(data, name)
    (target_dir / "src").mkdir(parents=True, exist_ok=True)
    (target_dir / "tests").mkdir(exist_ok=True)
    (target_dir / "src" / "__init__.py").write_text("", encoding="utf-8")
    (target_dir / "unit.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"created unit {name} in {target_dir}")
    return 0


# git hooks ---------------------------------------------------------------------------------------------------------

def git_hook(rt, argv) -> int:
    if not argv:
        raise EchoError("usage: git-hook <hook> [args]")
    hook, args = argv[0], argv[1:]
    qname = f"core:git-{hook}"
    owner, spec = rt.point_spec(qname)
    stdin = sys.stdin.read() if hook in STDIN_HOOKS and not sys.stdin.isatty() else ""
    point = Api(rt, "core").point(qname)
    payload = {"args": args, "stdin": stdin}
    if spec["mode"] == "veto":
        point.veto(payload)
    else:
        point.call(payload)
    return 0


def sync_cmd(rt, argv) -> int:
    from . import sync
    return sync.run(rt, Api(rt, "core"))


def test_cmd(rt, argv) -> int:
    from . import testing
    return testing.run(rt, argv)


def release_cmd(rt, argv) -> int:
    from . import release
    return release.make(rt, argv)


def import_cmd(rt, argv) -> int:
    """`import <echo 1 _echo/>`, run once by `echo-install import`: every core:import contribution takes its unit's
    data and settings; their `configure` goes into local's unit.json, their notes are printed. Twice is refused."""
    if len(argv) != 1:
        raise EchoError("usage: import <the echo 1 _echo/ directory>")
    v1 = Path(argv[0]).resolve()
    if not (v1 / "echo.py").is_file():
        raise EchoError(f"{v1}: not an echo 1 _echo/ (no echo.py)")
    mark = rt.common_dir / "echo" / "imported"
    if mark.exists():
        raise EchoError(f"this clone imported echo 1 already ({mark.read_text(encoding='utf-8').strip()})")
    local = rt.root / "_echo" / "local" / "unit.json"
    doc = json.loads(local.read_text(encoding="utf-8"))
    for cid, result in Api(rt, "core").point("core:import").call({"v1": str(v1), "common": str(rt.common_dir)}):
        unit = cid.split(":", 1)[0]
        if (result or {}).get("configure"):
            doc.setdefault("configure", {}).setdefault(unit, {}).update(result["configure"])
        for note in (result or {}).get("notes", []):
            print(f"{unit}: {note}")
    write_atomic(local, (json.dumps(doc, indent=2) + "\n").encode())
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(str(v1) + "\n", encoding="utf-8")
    return 0


CORE = {"context": context, "explain": explain, "where": where, "check": check, "new": new, "git-hook": git_hook,
        "sync": sync_cmd, "test": test_cmd, "release": release_cmd,
        "import": import_cmd}
