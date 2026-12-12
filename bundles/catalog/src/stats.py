"""Usage of the knowledge (store `hits`): every `prompt` and `search`, one file per branch (`<branch>.jsonl`), so
branches never append to one file. `stats` reads them all."""
import json
import re
from collections import Counter

from .dictionary import ALL
from .records import now


def _file(api) -> str:
    branch = api.git("symbolic-ref", "--short", "-q", "HEAD", check=False)
    return (re.sub(r"[^A-Za-z0-9._-]+", "_", branch).strip(".") or "detached") + ".jsonl"


def _log(api, record: dict) -> None:
    sha = api.git("rev-parse", "-q", "--verify", "HEAD", check=False) or None
    api.store("hits").append(_file(api), json.dumps({"time": now(), "sha": sha, **record}, ensure_ascii=False))


def log_prompt(api, areas, tags, served, missing) -> None:
    _log(api, {"areas": areas, "tags": tags, "served": served, "missing": missing})


def log_search(api, query: list[str], found: list) -> None:
    _log(api, {"query": query, "found": found})


def _records(api) -> list[dict]:
    return [json.loads(line) for p in sorted(api.store("hits").path.glob("*.jsonl"))
            for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def stats(api, cat) -> dict:
    """Hits per section, lowest first; requested sections that have no text; searches."""
    from .search import stale
    areas, tags = cat.areas.active, cat.tags.active
    records = _records(api)
    hits = [h for h in records if "served" in h]
    searches = [h for h in records if "query" in h]
    served = Counter((a, t) for h in hits for a, t in h["served"])
    missed = Counter((a, t) for h in hits for a, t in h["missing"])

    def order(key):
        a, t = key
        return (-1 if a == ALL else areas.index(a), -1 if t is None else tags.index(t))

    sections = [(a, t) for a, t, _ in cat.sections()]
    sections.sort(key=lambda k: (served[k], order(k)))
    missing = [k for k in missed if k[0] in areas and k[1] in tags and not cat.area(k[0])["tags"].get(k[1])]
    missing.sort(key=lambda k: (-missed[k], order(k)))
    queries = Counter(" ".join(h["query"]) for h in searches)
    nothing = Counter(" ".join(h["query"]) for h in searches if not h["found"])
    found = {(a, t) for h in searches for a, t in h["found"]}
    return {
        "calls": len(hits),
        "sections": [{"area": a, "tag": t, "hits": served[(a, t)]} for a, t in sections],
        "missing": [{"area": a, "tag": t, "hits": missed[(a, t)]} for a, t in missing],
        "searches": {"calls": len(searches), "nothing": nothing.most_common(), "top": queries.most_common(10),
                     "never": [{"area": a, "tag": t} for a, t in sections if (a, t) not in found],
                     "stale_keys": len(stale(api, cat))},
    }
