"""Search the knowledge by one or two words. Every section (an area's common text, or one tag's text in an area)
has search keys a cheap model wrote (`keys`; store `keys`, `<area>/<tag>.json`, `_all` for any area, `_common` for
the common text); a query matches keys, the area and tag names and the text, scored, weak matches cut. No model
runs at query time."""
import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path

from .dictionary import ALL

KEY_FULL, KEY_WORD, NAME, TEXT, TEXT_MAX = 10, 4, 3, 1, 3
STRONG = NAME  # a section needs a key or name hit; text alone only when nothing has one
WEAK = 2
SHARE = 3  # dropped: below 1/SHARE of the best score
COMMON_KEY = 0.5  # a key word in more than this share of the sections (of 4+) counts as a text hit
FULL, LISTED = 5, 20
MAX_KEYS = 25
ANY_DIR, COMMON = "_all", "_common"
PROMPT = Path(__file__).resolve().parent / "prompts" / "keys.md"


def stem(w: str) -> str:
    if w.endswith("ss"):
        return w
    for end in ("ing", "ed", "es", "s"):
        if w.endswith(end) and len(w) - len(end) >= 3:
            return w[:-len(end)]
    return w


def words(text: str) -> list[str]:
    return [stem(w) for w in re.split(r"[^a-z0-9_]+", text.lower()) if w]


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _rel(area: str, tag: str | None) -> str:
    return f"{ANY_DIR if area == ALL else area}/{tag or COMMON}.json"


def load_keys(api) -> dict[tuple[str, str | None], dict]:
    out = {}
    for p in api.store("keys").path.glob("*/*.json"):
        area = ALL if p.parent.name == ANY_DIR else p.parent.name
        out[(area, None if p.stem == COMMON else p.stem)] = json.loads(p.read_text(encoding="utf-8"))
    return out


def stale(api, cat, keys: dict | None = None) -> list[tuple[str, str | None, str]]:
    keys = load_keys(api) if keys is None else keys
    return [s for s in cat.sections() if keys.get((s[0], s[1]), {}).get("hash") != text_hash(s[2])]


def _score(query, keys, names, text, common) -> tuple[int, bool]:
    """Score of one section and whether it hit a key or a name."""
    score, strong = 0, False
    if sorted(query) in [sorted(k) for k in keys] and not set(query) <= common:
        score, strong = score + KEY_FULL, True
    key_words = {w for k in keys for w in k}
    for q in query:
        hit = False
        if q in key_words:
            score += TEXT if q in common else KEY_WORD
            strong |= q not in common
            hit = True
        if q in names:
            score, strong, hit = score + NAME, True, True
        n = min(text.count(q), TEXT_MAX)
        if n:
            score, hit = score + n * TEXT, True
        if not hit:
            return 0, False  # every word must match somewhere
    return score, strong


def find(api, cat, query_words: list[str]):
    """Matches best first as (score, area, tag, text), whether they are weak (text only), and every section with a
    score (for stats)."""
    query = list(dict.fromkeys(words(" ".join(query_words))))
    if not query or len(query) > 2:
        raise api.EchoError("search takes one or two words")
    keys = load_keys(api)
    secs = cat.sections()

    def fresh(a, t, text):  # keys of an older text do not count; names and text still match
        k = keys.get((a, t), {})
        return [words(x) for x in k.get("keys", [])] if k.get("hash") == text_hash(text) else []

    split = {(a, t): fresh(a, t, text) for a, t, text in secs}
    counts: dict[str, int] = {}
    for ks in split.values():
        for w in {w for k in ks for w in k}:
            counts[w] = counts.get(w, 0) + 1
    common = {w for w, n in counts.items() if len(secs) >= 4 and n > COMMON_KEY * len(secs)}
    scored, any_score = [], []
    for i, (a, t, text) in enumerate(secs):
        names = set(words(a.replace(".", " ") + " " + (t or "")))
        s, strong = _score(query, split[(a, t)], names, words(text), common)
        if s:
            any_score.append([a, t])
            scored.append((s, strong, i, a, t, text))
    strong_hits = [x for x in scored if x[1] and x[0] >= STRONG]
    weak = not strong_hits
    pool = strong_hits or [x for x in scored if x[0] >= WEAK]
    if not pool:
        return [], False, any_score
    best = max(x[0] for x in pool)
    pool = sorted((x for x in pool if x[0] * SHARE >= best), key=lambda x: (-x[0], x[2]))
    return [(s, a, t, text) for s, _, _, a, t, text in pool[:FULL + LISTED]], weak, any_score


def render(cat, query_words: list[str], hits: list, weak: bool) -> str:
    from .catalog import count
    q = " ".join(query_words)
    if not hits:
        roots = "".join(f"- `{a}`: {cat.areas.description(a)}\n" for a in cat.areas.roots()) or "(none)\n"
        return f'nothing found for "{q}"; areas:\n{roots}'
    full, listed, lines = [], [], 0
    for h in hits:
        n = count(h[3]) + 2
        if len(full) < FULL and lines + n <= cat.max_lines:
            full.append(h)
            lines += n
        else:
            listed.append(h)
    out = f'# search: "{q}"' + (" (weak: the words are only in the texts)" if weak else "") + "\n"
    for area in dict.fromkeys(a for _, a, _, _ in full):  # grouped by area, the best area first
        out += f"\n# area: {'any area' if area == ALL else area}\n"
        for _, _, t, text in sorted((h for h in full if h[1] == area), key=lambda h: h[2] is not None):
            out += ("" if t is None else f"\n## tag: {t}\n") + text + "\n"
    if listed:
        out += "\nmore:\n" + "".join(f"- {a} / {t or 'common'}: {' '.join(text.split())[:80]}\n"
                                     for _, a, t, text in listed)
        out += "run `python _echo/client/echo.py catalog prompt --area A --tag T` for the rest\n"
    return out


# keys ---------------------------------------------------------------------------------------------------------------

def parse_keys(output: str) -> list[str]:
    m = re.findall(r"<<<KEYS\n(.*?)\nKEYS>>>", output.replace("\r\n", "\n"), re.S)
    keys = []
    for line in (m[-1].split("\n") if m else []):
        k = " ".join(line.strip().strip("-*`").lower().split())
        if k and len(k.split()) <= 2 and k not in keys:
            keys.append(k)
    return keys[:MAX_KEYS]


def key_message(cat, area: str, tag: str | None, text: str) -> str:
    desc = cat.areas.description(area) if area != ALL else "any area"
    tdesc = cat.tags.description(tag) if tag else "the area's common text"
    return f"area: {area} ({desc})\ntag: {tag or 'common'} ({tdesc})\ntext:\n{text}"


def _write(store, area: str, tag: str | None, text: str, keys: list[str]) -> dict:
    entry = {"hash": text_hash(text), "keys": keys}
    store.write(_rel(area, tag), json.dumps(entry, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    return entry


def save_keys(api, area: str, tag: str | None, text: str, keys: list[str]) -> None:
    """The keys a model wrote for one section's text (`text`: the text they were written for)."""
    store = api.store("keys")
    with store.lock():
        _write(store, area, tag, text, keys)


def make_keys(api, cat, everything: bool, agent_tags: list[str], model_tag: str, parallel: int, batch=None) -> dict:
    """Keys for the stale sections (all with `everything`) by `batch(jobs, parallel)` (default: agents); the keys of
    sections that are gone are dropped. {"made", "failed", "stale"}."""
    store = api.store("keys")
    keys = load_keys(api)
    secs = cat.sections()
    todo = secs if everything else stale(api, cat, keys)
    made = failed = 0
    with store.lock():
        for (a, t) in set(keys) - {(a, t) for a, t, _ in secs}:
            p = store.path / _rel(a, t)
            p.unlink(missing_ok=True)
            if p.parent.is_dir() and not any(p.parent.iterdir()):
                p.parent.rmdir()
            keys.pop((a, t))
        if todo:
            tmp = Path(tempfile.mkdtemp(prefix="echo-keys-"))
            try:
                jobs = [{"id": str(i), "agent_tags": agent_tags, "model_tag": model_tag, "tools": False, "prompt_file": str(PROMPT),
                         "message": key_message(cat, a, t, text), "cwd": str(tmp), "log": str(tmp / f"{i}.log")}
                        for i, (a, t, text) in enumerate(todo)]
                if batch is None:
                    from echo_ext.agents import client
                    results, _ = client.batch(api, jobs, parallel)
                else:
                    results = batch(jobs, parallel)
                answers = {r["id"]: r for r in results}
                for j, (a, t, text) in zip(jobs, todo):
                    result = answers.get(j["id"], {})
                    got = parse_keys(result.get("reply", ""))
                    if result.get("code") == 0 and got:
                        keys[(a, t)] = _write(store, a, t, text, got)
                        made += 1
                    else:
                        failed += 1
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
    return {"made": made, "failed": failed, "stale": len(stale(api, cat, keys))}
