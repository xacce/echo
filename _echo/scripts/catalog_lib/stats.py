import json
import re
import subprocess
from collections import Counter
from pathlib import Path

from echo_lib.errors import EchoError
from echo_lib.gitinfo import head_sha
from echo_lib.history import now
from echo_lib.project import ALL


def hits_file(project) -> Path:
    """`hits/BRANCH.jsonl`: every branch appends to its own file, so no two branches change one file and their
    logs merge as they are. Detached HEAD (and no git) writes `hits/detached.jsonl`."""
    try:
        r = subprocess.run(["git", "-C", str(project.root), "symbolic-ref", "--short", "-q", "HEAD"],
                           capture_output=True, text=True)
        branch = r.stdout.strip() if r.returncode == 0 else ""
    except FileNotFoundError:
        branch = ""
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", branch).strip(".") or "detached"
    return project.hits_dir / f"{name}.jsonl"


def _append(project, record: dict) -> None:
    p = hits_file(project)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def log_hit(project, areas: list[str], tags: list[str], served: list, missing: list) -> None:
    try:
        sha = head_sha(project.root)
    except EchoError:
        sha = None
    _append(project, {"time": now(), "sha": sha, "areas": areas, "tags": tags, "served": served, "missing": missing})


def log_search(project, query: list[str], found: list) -> None:
    """A `search`: its words and every section it scored (shown or not)."""
    try:
        sha = head_sha(project.root)
    except EchoError:
        sha = None
    _append(project, {"time": now(), "sha": sha, "query": query, "found": found})


def hit_lines(project) -> list[str]:
    """Every logged line: the old single `hits.jsonl` and each branch's file."""
    paths = [project.hits_path] + (sorted(project.hits_dir.glob("*.jsonl")) if project.hits_dir.is_dir() else [])
    return [l for p in paths if p.exists() for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def _read_hits(project) -> list[dict]:
    return [json.loads(l) for l in hit_lines(project)]


def stats(project) -> dict:
    """Hits per existing section (area common, area/tag) and requested sections that have no text."""
    from .base import load
    base = load(project)
    areas, tags = project.areas().active, project.tags().active
    records = _read_hits(project)
    hits = [h for h in records if "served" in h]
    searches = [h for h in records if "query" in h]
    served = Counter((a, t) for h in hits for a, t in h["served"])
    missed = Counter((a, t) for h in hits for a, t in h["missing"])

    def order(key):
        a, t = key
        return (-1 if a == ALL else areas.index(a), -1 if t is None else tags.index(t))

    sections = []
    for a in [ALL, *areas]:
        v = base.get(a, {"common": "", "tags": {}})
        if v["common"]:
            sections.append((a, None))
        sections += [(a, t) for t in v["tags"] if t in tags]
    sections.sort(key=lambda k: (served[k], order(k)))
    missing = [k for k in missed if k[0] in areas and k[1] in tags and not base.get(k[0], {"tags": {}})["tags"].get(k[1])]
    missing.sort(key=lambda k: (-missed[k], order(k)))
    from .search import stale
    queries = Counter(" ".join(h["query"]) for h in searches)
    nothing = Counter(" ".join(h["query"]) for h in searches if not h["found"])
    found = {(a, t) for h in searches for a, t in h["found"]}
    return {
        "searches": {
            "calls": len(searches),
            "nothing": nothing.most_common(),
            "top": queries.most_common(10),
            "never": [{"area": a, "tag": t} for a, t in sections if (a, t) not in found],
            "stale_keys": len(stale(project)),
        },
        "calls": len(hits),
        "sections": [{"area": a, "tag": t, "hits": served[(a, t)]} for a, t in sections],
        "missing": [{"area": a, "tag": t, "hits": missed[(a, t)]} for a, t in missing],
    }
