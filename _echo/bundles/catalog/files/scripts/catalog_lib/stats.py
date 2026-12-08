import json
from collections import Counter

from echo_lib.errors import EchoError
from echo_lib.gitinfo import head_sha
from echo_lib.history import now
from echo_lib.project import ALL


def log_hit(project, areas: list[str], tags: list[str], served: list, missing: list) -> None:
    try:
        sha = head_sha(project.root)
    except EchoError:
        sha = None
    record = {"time": now(), "sha": sha, "areas": areas, "tags": tags, "served": served, "missing": missing}
    project.hits_path.parent.mkdir(parents=True, exist_ok=True)
    with project.hits_path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _read_hits(project) -> list[dict]:
    if not project.hits_path.exists():
        return []
    return [json.loads(l) for l in project.hits_path.read_text(encoding="utf-8").splitlines() if l.strip()]


def stats(project) -> dict:
    """Hits per existing section (area common, area/tag) and requested sections that have no text."""
    from .base import load
    base = load(project)
    areas, tags = project.areas().active, project.tags().active
    hits = _read_hits(project)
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
    return {
        "calls": len(hits),
        "sections": [{"area": a, "tag": t, "hits": served[(a, t)]} for a, t in sections],
        "missing": [{"area": a, "tag": t, "hits": missed[(a, t)]} for a, t in missing],
    }
