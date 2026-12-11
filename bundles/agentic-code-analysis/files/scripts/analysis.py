"""LLM code analysis: split the code into units, run agents on every unit, validate and merge their JSONL.

    python _echo/echo.py run analysis run [--only NAME ...] [--changed-from BASE] [--out DIR]
    python _echo/echo.py run analysis split --paths P [P ...] [--max-lines N]
    python _echo/echo.py run analysis merge --profile NAME --out DIR INPUT.jsonl [...]
    python _echo/echo.py run analysis profiles

`run` takes every analysis from the project config `_echo/analysis.json` (see the analysis-gate knowledge):
which profile, on which paths, by which models. Steps, all scripts except the agent:

1. split: source files in scope -> units. Unit = module (nearest dir with a build manifest), chunked and packed
   to `max_lines`. With --changed-from only files changed since BASE are in scope.
2. agents: one job per unit per model (agents bundle). Message: SCOPE, OWN (the unit's files), OUT, NOTES.
3. merge: every record is validated against the profile schema and the source; invalid records are rejected
   and listed, never fixed. Models are united: same location -> the higher grade wins.
   A job whose agent failed, wrote no summary or mostly invalid records runs again (`retries`, default 2).
   A job that hit its `timeout` (optional, none by default) is not run again: the run is not
   trusted and the gate blocks the PR.

Profile = `<name>.md` (the agent prompt) + `<name>.json` (grades, kinds, sources; optional `guidance`: advice per kind
that the gate prints, `_` = the general note), looked up in
`_echo/analysis/profiles/` (project) first, then `_echo/scripts/analysis_profiles/` (bundled).
Run output (outside the repo, so agents never see earlier reports): DIR/<analysis>/{report.md, merged.jsonl,
units.json, <unit>@<model>.jsonl, <unit>@<model>.log}.
"""
import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # _echo/: echo_lib
import agents  # noqa: E402
from echo_lib import gitinfo  # noqa: E402

if not hasattr(gitinfo, "worktree"):  # a bundle newer than the core: say what to do, never a traceback
    print("echo's core is older than this bundle: `python echo.py install <project>` first, then "
          "`python _echo/echo.py bundle upgrade`", file=sys.stderr)
    raise SystemExit(1)

ROOT = gitinfo.worktree()  # the checkout this run analyses, never a caller's ECHO_ROOT
CONFIG = "_echo/analysis.json"
PROFILE_DIRS = ("_echo/analysis/profiles", "_echo/scripts/analysis_profiles")
DEFAULT_MODELS = [{"backend": "claude", "model": "haiku"},
                  {"backend": "opencode", "model": "opencode-go/deepseek-v4.1-flash"}]

MANIFESTS = ("*.asmdef", "*.csproj", "*.fsproj", "package.json", "Cargo.toml", "go.mod", "pyproject.toml",
             "setup.py", "pom.xml", "build.gradle", "build.gradle.kts", "CMakeLists.txt", "*.gemspec", "mix.exs",
             "composer.json", "Package.swift", "*.cabal")
SOURCE_EXT = {".cs", ".fs", ".java", ".kt", ".kts", ".scala", ".go", ".rs", ".c", ".h", ".cc", ".cpp", ".hpp",
              ".cxx", ".m", ".mm", ".swift", ".py", ".rb", ".php", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
              ".lua", ".dart", ".ex", ".exs", ".erl", ".hs", ".clj", ".zig", ".nim", ".sh"}
DEFAULT_EXCLUDE = ("*/test/*", "*/tests/*", "*/Tests/*", "*/__tests__/*", "*/spec/*", "*_test.*", "*.test.*",
                   "*.spec.*", "*/node_modules/*", "*/bin/*", "*/obj/*", "*/target/*", "*/dist/*", "*/build/*",
                   "*/vendor/*")

TYPES = {"problem": ("grade", "kind", "path", "line", "check", "source", "reachable", "why"),
         "finding": ("path", "line", "check", "what"),
         "keep": ("path", "line", "check", "reason"),
         "summary": ("candidates", "problems", "keep", "normal", "findings")}
TEXT = ("reachable", "why", "what", "reason")
ADVICE = re.compile(r"\b(should|consider|recommend\w*|suggest\w*|better to|ought to|it is advisable)\b", re.I)
LIMITS = {"keep": 10, "finding": 10}
WINDOW = 2


class AnalysisError(Exception):
    pass


# ---------- config and profiles

def load_config(root: Path = ROOT) -> dict:
    p = root / CONFIG
    if not p.exists():
        raise AnalysisError(f"no {CONFIG}: the project config says what to analyse (see the analysis-gate knowledge)")
    cfg = json.loads(p.read_text(encoding="utf-8-sig"))
    if not cfg.get("analyses"):
        raise AnalysisError(f"{CONFIG}: 'analyses' is empty")
    for a in cfg["analyses"]:
        if not a.get("profile") or not a.get("paths"):
            raise AnalysisError(f"{CONFIG}: every analysis needs 'profile' and 'paths'")
        a.setdefault("name", a["profile"])
    return cfg


def find_profile(name: str, root: Path = ROOT) -> tuple[Path, dict]:
    for d in PROFILE_DIRS:
        md, js = root / d / f"{name}.md", root / d / f"{name}.json"
        if md.exists() and js.exists():
            return md, json.loads(js.read_text(encoding="utf-8-sig"))
    raise AnalysisError(f"profile {name!r} not found (needs {name}.md and {name}.json in {' or '.join(PROFILE_DIRS)})")


def list_profiles(root: Path = ROOT) -> list[str]:
    names = set()
    for d in PROFILE_DIRS:
        names |= {p.stem for p in (root / d).glob("*.json") if (root / d / f"{p.stem}.md").exists()}
    return sorted(names)


# ---------- split

def _matches(rel: str, patterns) -> bool:
    return any(rel == p.rstrip("/") or rel.startswith(p.rstrip("/") + "/") or fnmatch.fnmatch(rel, p)
               for p in patterns)


def git_files(root: Path) -> list[str]:
    r = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=root,
                       capture_output=True, text=True, encoding="utf-8")
    return [l for l in r.stdout.splitlines() if l]


def changed_files(root: Path, base: str) -> set[str]:
    r = subprocess.run(["git", "diff", "--name-only", "--diff-filter=ACMR", f"{base}...HEAD"], cwd=root,
                       capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise AnalysisError(f"git diff {base}...HEAD failed: {r.stderr.strip()}")
    return set(r.stdout.split())


def select(root: Path, paths, exclude=(), only=None) -> list[str]:
    out = []
    for rel in git_files(root):
        if Path(rel).suffix.lower() not in SOURCE_EXT or not (root / rel).is_file():
            continue
        if not _matches(rel, paths) or _excluded(rel, exclude):
            continue
        if only is not None and rel not in only:
            continue
        out.append(rel)
    return sorted(out)


def _excluded(rel: str, exclude) -> bool:
    return any(fnmatch.fnmatch("/" + rel, g) for g in DEFAULT_EXCLUDE) or _matches(rel, exclude)


def _module_of(root: Path, rel: str) -> str:
    d = Path(rel).parent
    while True:
        full = root / d
        if any(fnmatch.fnmatch(n, m) for n in os.listdir(full) for m in MANIFESTS):
            return d.as_posix()
        if d == Path(".") or d == d.parent:
            return Path(rel).parent.as_posix()
        d = d.parent


def _lines(path: Path) -> int:
    return path.read_bytes().count(b"\n") + 1


def split(root: Path, files: list[str], max_lines: int = 1500) -> list[dict]:
    """Units [{"name", "files", "lines"}]: module per unit, chunked over max_lines, small ones packed together."""
    mods: dict[str, list[str]] = {}
    for f in files:
        mods.setdefault(_module_of(root, f), []).append(f)
    units = []
    for m in sorted(mods):
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", m).strip("_") or "root"
        chunk, size, part = [], 0, 1
        for f in mods[m]:
            n = _lines(root / f)
            if chunk and size + n > max_lines:
                units.append({"name": f"{name}#{part}", "files": chunk, "lines": size})
                chunk, size, part = [], 0, part + 1
            chunk.append(f)
            size += n
        if chunk:
            units.append({"name": name if part == 1 else f"{name}#{part}", "files": chunk, "lines": size})
    packed = []
    for u in sorted(units, key=lambda u: -u["lines"]):
        for p in packed:
            if p["lines"] + u["lines"] <= max_lines:
                p["name"] += "+" + u["name"]
                p["files"] += u["files"]
                p["lines"] += u["lines"]
                break
        else:
            packed.append(dict(u, files=list(u["files"])))
    return packed


# ---------- merge

def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s)


class Source:
    def __init__(self, root: Path):
        self.root, self.cache = root, {}

    def lines(self, rel: str):
        if rel not in self.cache:
            f = self.root / rel
            self.cache[rel] = f.read_text(encoding="utf-8", errors="replace").split("\n") if f.is_file() else None
        return self.cache[rel]

    def verify(self, rel: str, line: int, check: str):
        ls = self.lines(rel)
        if ls is None:
            return "file not found"
        if not 1 <= line <= len(ls):
            return f"line {line} out of range (1..{len(ls)})"
        text = _norm("".join(ls[max(0, line - 1 - WINDOW): line + WINDOW]))
        parts = [_norm(p) for p in re.split(r"\.\.\.|\u2026", check) if _norm(p)]
        if not parts:
            return "empty check"
        return None if all(p in text for p in parts) else f"check text not found near line {line}"


def _check_returns(rec: dict, src: Source):
    r = rec["returns"]
    if not isinstance(r, list) or len(r) < 2:
        return "returns must list at least 2 failing exits"
    for x in r:
        if isinstance(x, int) and not isinstance(x, bool):
            rel, line = rec["path"], x
        elif isinstance(x, str) and re.fullmatch(r"[^:]+:\d+", x):
            rel, line = x.rsplit(":", 1)
            line = int(line)
        else:
            return f"bad returns entry {x!r}"
        ls = src.lines(rel.replace("\\", "/"))
        if ls is None or not 1 <= line <= len(ls):
            return f"returns entry {x!r} points nowhere"
    return None


def validate(rec: dict, schema: dict, src: Source, own=None):
    t = rec.get("type")
    fields = TYPES.get(t)
    if fields is None:
        return f"unknown type {t!r}"
    allowed = set(fields) | {"type"}
    if t == "problem" and rec.get("kind") in schema.get("returns_kinds", ()):
        allowed.add("returns")
        if "returns" not in rec:
            return f"{rec['kind']} requires returns"
    extra = sorted(set(rec) - allowed)
    if extra:
        return f"extra fields {extra}"
    missing = [k for k in fields if rec.get(k) in ("", None)]
    if missing:
        return f"missing fields {missing}"
    if t == "summary":
        return None if all(isinstance(rec[k], int) for k in fields) else "summary values must be ints"
    if not isinstance(rec["line"], int) or isinstance(rec["line"], bool):
        return "line must be int"
    rec["path"] = rec["path"].replace("\\", "/")
    if own is not None and rec["path"] not in own:
        return f"path {rec['path']} is not in OWN"
    for k in TEXT:
        m = ADVICE.search(str(rec.get(k, "")))
        if m:
            return f"recommendation in {k}: {m[0]!r}"
    if t == "problem":
        for k, enum in (("grade", "grades"), ("kind", "kinds"), ("source", "sources")):
            if rec[k] not in schema[enum]:
                return f"bad {k} {rec[k]!r}"
        if "returns" in rec:
            err = _check_returns(rec, src)
            if err:
                return err
    return src.verify(rec["path"], rec["line"], rec["check"])


def merge(root: Path, schema: dict, inputs: list[Path], own: dict | None = None) -> dict:
    """Validate and unite JSONL files. own: input stem -> allowed paths. Returns problems, findings, keeps,
    rejected [(input, line, error, record)], errors [text] (missing output / summary) and the summary totals."""
    src, grades = Source(root), schema["grades"]
    probs, finds, keeps, rejected, errors = {}, {}, {}, [], []
    total = dict.fromkeys(TYPES["summary"], 0)
    for inp in inputs:
        name = inp.stem
        if not inp.is_file():
            errors.append(f"{name}: no output file")
            continue
        got_summary, seen = False, dict.fromkeys(LIMITS, 0)
        for n, raw in enumerate(inp.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            raw = raw.strip()
            if not raw:
                continue
            try:
                rec = json.loads(raw)
            except ValueError:
                rejected.append((name, n, "not JSON", raw[:160]))
                continue
            err = validate(rec, schema, src, (own or {}).get(name)) if isinstance(rec, dict) else "not an object"
            if err:
                rejected.append((name, n, err, raw[:160]))
                continue
            t = rec["type"]
            if t == "summary":
                got_summary = True
                for k in total:
                    total[k] += rec[k]
                continue
            if t in seen:
                seen[t] += 1
                if seen[t] > LIMITS[t]:
                    rejected.append((name, n, f"over {LIMITS[t]} {t} records", raw[:160]))
                    continue
            rec["input"] = name
            key = (rec["path"], rec["line"])
            if t == "problem":
                old = probs.get(key)
                if old is None or grades.index(rec["grade"]) < grades.index(old["grade"]):
                    probs[key] = rec
            else:
                (finds if t == "finding" else keeps).setdefault(key, rec)
        if not got_summary:
            errors.append(f"{name}: no summary record")
    for d in (finds, keeps):
        for k in [k for k in d if k in probs]:
            del d[k]
    order = lambda r: (r["path"], r["line"])  # noqa: E731
    return {"problems": sorted(probs.values(), key=lambda r: (grades.index(r["grade"]), *order(r))),
            "findings": sorted(finds.values(), key=order), "keeps": sorted(keeps.values(), key=order),
            "rejected": rejected, "errors": errors, "total": total}


def _cell(s) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ").strip()


def report(m: dict, title: str, grades) -> str:
    by = {g: sum(r["grade"] == g for r in m["problems"]) for g in grades}
    o = [f"# {title}", "",
         f"Problems: {len(m['problems'])} ({' · '.join(f'{g} {by[g]}' for g in grades)}) · findings "
         f"{len(m['findings'])} · keep {len(m['keeps'])} · candidates reviewed {m['total']['candidates']} · "
         f"rejected records {len(m['rejected'])}", "", "## Problems", "",
         "| # | Grade | Kind | Location | Check | Value source | Reachable from | What happens |",
         "|---|---|---|---|---|---|---|---|"]
    for i, r in enumerate(m["problems"], 1):
        why = r["why"] + (" Failing exits: " + ", ".join(map(str, r["returns"])) + "." if "returns" in r else "")
        o.append(f"| {i} | {r['grade']} | {r['kind']} | `{r['path']}:{r['line']}` | `{_cell(r['check'])}` | "
                 f"{r['source']} | {_cell(r['reachable'])} | {_cell(why)} |")
    o += ["", "## Findings (outside the problem kinds)", "", "| Location | Check | What |", "|---|---|---|"]
    o += [f"| `{r['path']}:{r['line']}` | `{_cell(r['check'])}` | {_cell(r['what'])} |" for r in m["findings"]]
    o += ["", "## Keep (legitimate, do not touch)", "", "| Location | Check | Reason |", "|---|---|---|"]
    o += [f"| `{r['path']}:{r['line']}` | `{_cell(r['check'])}` | {_cell(r['reason'])} |" for r in m["keeps"]]
    if m["rejected"] or m["errors"]:
        o += ["", "## Rejected", "", "| Input | Line | Error | Record |", "|---|---|---|---|"]
        o += [f"| {e} | | | |" for e in m["errors"]]
        o += [f"| {u} | {n} | {_cell(e)} | `{_cell(r)}` |" for u, n, e, r in m["rejected"]]
    return "\n".join(o) + "\n"


# ---------- run

def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", s).strip("-")


def _broken(root: Path, schema: dict, d: Path, job: dict, result: dict, own: dict) -> bool:
    """A job to run again: the agent failed, wrote no summary, or most of its records are invalid
    (a model that ignored the format). A timed-out job is never run again."""
    if result["code"] == agents.TIMEOUT_CODE:
        return False
    if result["code"] != 0:
        return True
    m = merge(root, schema, [d / f"{job['id']}.jsonl"], own)
    kept = len(m["problems"]) + len(m["findings"]) + len(m["keeps"])
    return bool(m["errors"]) or len(m["rejected"]) > kept


def _failure(code: int) -> str:
    return "timed out" if code == agents.TIMEOUT_CODE else f"agent exit code {code}"


def run_one(root: Path, cfg: dict, a: dict, out: Path, base: str | None = None) -> dict:
    """Run one analysis of the config. Returns {"name", "dir", "units", ...merge result} with "errors" holding
    every reason the run cannot be trusted (agent failed, no output, working tree changed)."""
    prompt, schema = find_profile(a["profile"], root)
    only = changed_files(root, base) if base else None
    files = select(root, a["paths"], a.get("exclude", ()), only)
    d = out / _slug(a["name"])
    d.mkdir(parents=True, exist_ok=True)
    units = split(root, files, int(cfg.get("max_lines", 1500)))
    (d / "units.json").write_text(json.dumps(units, indent=1), encoding="utf-8")
    res = {"name": a["name"], "dir": str(d), "units": units}
    if not units:
        return {**res, "problems": [], "findings": [], "keeps": [], "rejected": [], "errors": [],
                "total": dict.fromkeys(TYPES["summary"], 0)}
    models = a.get("models") or cfg.get("models") or DEFAULT_MODELS
    jobs, own = [], {}
    for u in units:
        for mdl in models:
            jid = f"{u['name']}@{_slug(mdl['model'])}"
            own[jid] = set(u["files"])
            msg = (f"Execute the task below.\nSCOPE: {' '.join(a['paths'])}\nOWN:\n"
                   + "\n".join(f"- {f}" for f in u["files"])
                   + f"\nOUT: {(d / (jid + '.jsonl')).as_posix()}\nNOTES: {a.get('notes', '')}")
            jobs.append({"id": jid, "backend": mdl["backend"], "model": mdl["model"], "effort": mdl.get("effort"),
                         "prompt_file": str(prompt), "message": msg, "cwd": str(root),
                         "timeout": cfg.get("timeout"), "log": str(d / f"{jid}.log")})
    results, left = agents.batch(jobs, int(cfg.get("parallel", 8)), str(root))
    for attempt in range(1, int(cfg.get("retries", 2)) + 1):
        redo = [j for j, r in zip(jobs, results) if _broken(root, schema, d, j, r, own)]
        if not redo:
            break
        for j in redo:  # the failed attempt stays next to the new one: <id>.try<N>.{jsonl,log}
            for ext in (".jsonl", ".log"):
                p = d / f"{j['id']}{ext}"
                if p.exists():
                    p.replace(d / f"{j['id']}.try{attempt}{ext}")
        again, more = agents.batch(redo, int(cfg.get("parallel", 8)), str(root))
        by_id = {r["id"]: r for r in again}
        results = [by_id.get(r["id"], r) for r in results]
        left = sorted(set(left) | set(more))
    m = merge(root, schema, [d / f"{j['id']}.jsonl" for j in jobs], own)
    m["errors"] = [f"{r['id']}: {_failure(r['code'])} (log {r['log']})" for r in results if r["code"] != 0] \
        + m["errors"] + ([f"agents changed the working tree: {', '.join(left)}"] if left else [])
    (d / "report.md").write_text(report(m, f"{a['name']} ({a['profile']})", schema["grades"]), encoding="utf-8")
    with open(d / "merged.jsonl", "w", encoding="utf-8") as h:
        for r in m["problems"] + m["findings"]:
            h.write(json.dumps(r, ensure_ascii=False) + "\n")
    return {**res, **m}


def run(root: Path = ROOT, only_names=None, base: str | None = None, out: Path | None = None) -> list[dict]:
    cfg = load_config(root)
    out = out or Path(tempfile.gettempdir()) / "echo-analysis" / f"{_slug(root.name)}-{time.strftime('%Y%m%d-%H%M%S')}"
    return [run_one(root, cfg, a, out, base) for a in cfg["analyses"] if not only_names or a["name"] in only_names]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="analysis")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the analyses of _echo/analysis.json")
    r.add_argument("--only", nargs="*")
    r.add_argument("--changed-from", metavar="BASE")
    r.add_argument("--out")
    s = sub.add_parser("split", help="print the units for paths")
    s.add_argument("--paths", nargs="+", required=True)
    s.add_argument("--exclude", nargs="*", default=[])
    s.add_argument("--max-lines", type=int, default=1500)
    g = sub.add_parser("merge", help="validate and merge JSONL files")
    g.add_argument("--profile", required=True)
    g.add_argument("--out", required=True)
    g.add_argument("inputs", nargs="+")
    sub.add_parser("profiles", help="list the available profiles")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "profiles":
            print("\n".join(list_profiles()))
            return 0
        if a.cmd == "split":
            print(json.dumps(split(ROOT, select(ROOT, a.paths, a.exclude), a.max_lines), indent=1))
            return 0
        if a.cmd == "merge":
            _, schema = find_profile(a.profile)
            m = merge(ROOT, schema, [Path(p) for p in a.inputs])
            Path(a.out).mkdir(parents=True, exist_ok=True)
            (Path(a.out) / "report.md").write_text(report(m, a.profile, schema["grades"]), encoding="utf-8")
            print(f"problems={len(m['problems'])} findings={len(m['findings'])} rejected={len(m['rejected'])}")
            return 1 if m["rejected"] or m["errors"] else 0
        bad = False
        for res in run(ROOT, a.only, a.changed_from, Path(a.out) if a.out else None):
            print(f"{res['name']}: problems={len(res['problems'])} findings={len(res['findings'])} "
                  f"rejected={len(res['rejected'])} report={res['dir']}/report.md")
            for e in res["errors"]:
                print(f"  error: {e}")
            bad |= bool(res["errors"])
        return 1 if bad else 0
    except AnalysisError as e:
        print(f"analysis: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
