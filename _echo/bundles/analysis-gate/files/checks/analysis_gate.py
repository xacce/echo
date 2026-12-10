"""PR gate: run the analyses of _echo/analysis.json on the files changed since the PR base, block on problems.

Runs on `echo:pre-pr` (pr open). A problem blocks when its grade is in the analysis' `block` list (default ["A"])
and its line, or one of its `returns` exits, is a line the PR added or changed. Problems on untouched lines are
in the report only. A run that cannot be trusted (agent failed, no output, working tree changed) blocks too.
Output follows the check contract: exit 0 = pass, otherwise one line per problem, `path:line: GRADE KIND: why`,
then the profile's `guidance` for the kinds found (the `_` note first, each kind once).
"""
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # _echo/: echo_lib of the checkout the check is in
from echo_lib import gitinfo  # noqa: E402

if not hasattr(gitinfo, "worktree"):  # a bundle newer than the core: say what to do, never a traceback
    print("echo's core is older than this bundle: `python echo.py install <project>` first, then "
          "`python _echo/echo.py bundle upgrade`")
    sys.exit(1)

ROOT = gitinfo.worktree()  # the worktree this check runs in, never a runner's ECHO_ROOT of the main checkout
sys.path.insert(0, str(ROOT / "_echo" / "scripts"))
import analysis  # noqa: E402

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


def pr_base(root: Path) -> str:
    if os.environ.get("ECHO_PR_BASE"):
        return os.environ["ECHO_PR_BASE"]
    import pr
    return pr.base(root, fetch=False)


def main() -> int:
    try:
        cfg = analysis.load_config(ROOT)
        base = pr_base(ROOT)
        changed = changed_lines(ROOT, base)
        out = []
        for res in analysis.run(ROOT, base=base):
            a = next(x for x in cfg["analyses"] if x["name"] == res["name"])
            report = Path(res["dir"]) / "report.md"
            lines = [f"{res['name']}: run not trusted: {e}" for e in res["errors"]]
            found = blocking(res["problems"], changed, a.get("block", ["A"]))
            lines += [f"{p['path']}:{p['line']}: {p['grade']} {p['kind']}: {p['why']}" for p in found]
            lines += guidance(analysis.find_profile(a["profile"], ROOT)[1], found)
            if lines:
                out += lines + [f"{res['name']}: full report {report.as_posix()}"]
    except analysis.AnalysisError as e:
        print(f"analysis gate: {e}")
        return 1
    if out:
        print("\n".join(out))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
