"""analysis run | split | merge | profiles (analysis.py says what each does)."""
import argparse
import json
from pathlib import Path

from . import analysis


def _parse(cmd: str, argv, build) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog=f"analysis {cmd}")
    build(ap)
    return ap.parse_args(argv)


def _guard(api, fn) -> int:
    try:
        return fn()
    except analysis.AnalysisError as e:
        raise api.EchoError(f"analysis: {e}")


def run(api, argv) -> int:
    def b(ap):
        ap.add_argument("--only", nargs="*", help="only these analyses (by name)")
        ap.add_argument("--changed-from", metavar="BASE", help="only the files changed since BASE")
        ap.add_argument("--out", help="the run's directory (default: a new one in the clone store runs)")
    a = _parse("run", argv, b)

    def go() -> int:
        bad = False
        for res in analysis.run(api, a.only, a.changed_from, Path(a.out) if a.out else None):
            print(f"{res['name']}: problems={len(res['problems'])} findings={len(res['findings'])} "
                  f"rejected={len(res['rejected'])} report={Path(res['dir']).as_posix()}/report.md")
            for e in res["errors"]:
                print(f"  error: {e}")
            bad |= bool(res["errors"])
        return 1 if bad else 0
    return _guard(api, go)


def split(api, argv) -> int:
    def b(ap):
        ap.add_argument("--paths", nargs="+", required=True)
        ap.add_argument("--exclude", nargs="*", default=[])
        ap.add_argument("--max-lines", type=int, default=api.settings["max_lines"])
    a = _parse("split", argv, b)
    root = api.project.root
    print(json.dumps(analysis.split(root, analysis.select(root, a.paths, a.exclude), a.max_lines), indent=1))
    return 0


def merge(api, argv) -> int:
    def b(ap):
        ap.add_argument("--profile", required=True)
        ap.add_argument("--out", required=True)
        ap.add_argument("inputs", nargs="+")
    a = _parse("merge", argv, b)

    def go() -> int:
        _, schema = analysis.find_profile(api, a.profile)
        m = analysis.merge(api.project.root, schema, [Path(p) for p in a.inputs])
        Path(a.out).mkdir(parents=True, exist_ok=True)
        (Path(a.out) / "report.md").write_text(analysis.report(m, a.profile, schema["grades"]), encoding="utf-8")
        print(f"problems={len(m['problems'])} findings={len(m['findings'])} rejected={len(m['rejected'])}")
        return 1 if m["rejected"] or m["errors"] else 0
    return _guard(api, go)


def profiles(api, argv) -> int:
    _parse("profiles", argv, lambda ap: None)
    return _guard(api, lambda: print("\n".join(analysis.profiles(api))) or 0)
