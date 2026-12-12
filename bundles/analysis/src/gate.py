"""PR gate (pr:before): run the analyses on the files the PR changed since its base, refuse on blocking problems.

A problem blocks when its grade is in the analysis' `block` list (default ["A"]) and its line, or one of its
`returns` exits, is a line the PR added or changed. Problems on untouched lines are in the report only. A run that
cannot be trusted (agent failed, no output, working tree changed) refuses too. The refusal: one line per problem,
`path:line: GRADE KIND: why`, then the profile's `guidance` for the kinds found (the `_` note first, each kind once),
then where the full report is. Runs in the worktree `pr open` runs in; turn it off with local's
`disable: ["analysis:gate"]`.
"""
import re
import subprocess
from pathlib import Path

from . import analysis

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def changed_lines(root: Path, base: str) -> dict[str, set[int]]:
    r = subprocess.run(["git", "diff", "-U0", "--no-color", "--diff-filter=ACMR", f"{base}...HEAD"], cwd=root,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise analysis.AnalysisError(f"git diff {base}...HEAD failed: {r.stderr.strip()}")
    out, path = {}, None
    for line in r.stdout.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
        elif path and (m := HUNK.match(line)):
            start, count = int(m[1]), int(m[2] if m[2] is not None else 1)
            out.setdefault(path, set()).update(range(start, start + count))
    return out


def _lines_of(p: dict) -> list[tuple[str, int]]:
    locs = [(p["path"], p["line"])]
    for x in p.get("returns", ()):
        if isinstance(x, int):
            locs.append((p["path"], x))
        else:
            rel, n = str(x).rsplit(":", 1)
            locs.append((rel.replace("\\", "/"), int(n)))
    return locs


def blocking(problems: list[dict], changed: dict[str, set[int]], block) -> list[dict]:
    return [p for p in problems if p["grade"] in block and any(n in changed.get(f, ()) for f, n in _lines_of(p))]


def guidance(schema: dict, problems: list[dict]) -> list[str]:
    """The profile's advice for the kinds found: the general note, then each kind once."""
    g = schema.get("guidance", {})
    kinds = sorted({p["kind"] for p in problems if p["kind"] in g})
    if not kinds:
        return []
    return [""] + ([g["_"]] if "_" in g else []) + [f"{k}: {g[k]}" for k in kinds] + [""]


def gate(api, payload) -> None:
    root, base = api.project.root, payload["base"]
    try:
        cfg = analysis.config(api)
        changed = changed_lines(root, base)
        out = []
        for res in analysis.run(api, base=base):
            a = next(x for x in cfg["analyses"] if x["name"] == res["name"])
            lines = [f"{res['name']}: run not trusted: {e}" for e in res["errors"]]
            found = blocking(res["problems"], changed, a.get("block", ["A"]))
            lines += [f"{p['path']}:{p['line']}: {p['grade']} {p['kind']}: {p['why']}" for p in found]
            lines += guidance(res["schema"], found)
            if lines:
                out += lines + [f"{res['name']}: full report {(Path(res['dir']) / 'report.md').as_posix()}"]
    except analysis.AnalysisError as e:
        raise api.Refuse(f"analysis gate: {e}")
    if out:
        raise api.Refuse("\n".join(out))
