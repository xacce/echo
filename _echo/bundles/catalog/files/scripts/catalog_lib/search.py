"""Search the knowledge by one or two words. Every section (an area's common text, or one tag's text in an area)
has search keys a cheap model wrote (`keys`, `_echo/search/AREA/TAG.json`, one file per section); a query matches keys, the area and tag
names and the text, scored, weak matches cut. No model runs at query time."""
import hashlib
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

from echo_lib.errors import EchoError
from echo_lib.project import ALL, write_if_changed, write_text
from . import limits
from .knowledge import ANY_DIR, COMMON

KEY_FULL, KEY_WORD, NAME, TEXT, TEXT_MAX = 10, 4, 3, 1, 3  # scores, see docs/design/search.md
STRONG = NAME  # a section needs a key or name hit; text alone only when nothing has one
WEAK = 2
SHARE = 3  # dropped: below 1/SHARE of the best score
COMMON_KEY = 0.5  # a key word in more than this share of the sections (of 4+) counts as a text hit
FULL, LISTED = 5, 20
MAX_KEYS = 25
PROMPT = Path(__file__).resolve().parent.parent / "prompts" / "keys.md"


def keys_path(project) -> Path:
    """The old file of every section's keys; still read under the section files, `keys` folds it into them."""
    return project.echo_dir / "search" / "keys.json"


def keys_dir(project) -> Path:
    return project.echo_dir / "search"


def section_keys_path(project, area: str, tag: str | None) -> Path:
    """One file per section: branches that change different sections never touch the same keys file."""
    return keys_dir(project) / (ANY_DIR if area == ALL else area) / f"{tag or COMMON}.json"


def _section_files(project) -> dict[str, Path]:
    out = {}
    d = keys_dir(project)
    for p in sorted(d.glob("*/*.json")) if d.is_dir() else []:
        area = ALL if p.parent.name == ANY_DIR else p.parent.name
        out[section_id(area, None if p.stem == COMMON else p.stem)] = p
    return out


def stem(w: str) -> str:
    if w.endswith("ss"):
        return w
    for end in ("ing", "ed", "es", "s"):
        if w.endswith(end) and len(w) - len(end) >= 3:
            return w[:-len(end)]
    return w


def words(text: str) -> list[str]:
    return [stem(w) for w in re.split(r"[^a-z0-9_]+", text.lower()) if w]


def sections(project) -> list[tuple[str, str | None, str]]:
    """(area, tag or None for the common text, text) of every non-empty section, in index order."""
    from .base import load
    base, tags = load(project), project.tags().active
    out = []
    for a in [ALL, *project.areas().active]:
        v = base.get(a, {"common": "", "tags": {}})
        if v["common"] and a != ALL:
            out.append((a, None, v["common"]))
        out += [(a, t, v["tags"][t]) for t in tags if v["tags"].get(t)]
    return out


def section_id(area: str, tag: str | None) -> str:
    return f"{area}\t{tag or ''}"


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_keys(project) -> dict:
    p = keys_path(project)
    keys = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    keys.update({sid: json.loads(f.read_text(encoding="utf-8")) for sid, f in _section_files(project).items()})
    return keys


def save_all(project, keys: dict) -> None:
    """Writes every section's file, drops the files of sections that are gone and the old single file."""
    for sid, f in _section_files(project).items():
        if sid not in keys:
            f.unlink()
            if not any(f.parent.iterdir()):
                f.parent.rmdir()
    for sid, v in keys.items():
        area, _, tag = sid.partition("\t")
        write_if_changed(section_keys_path(project, area, tag or None),
                         json.dumps(v, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    keys_path(project).unlink(missing_ok=True)


def stale(project, keys: dict | None = None) -> list[tuple[str, str | None, str]]:
    keys = load_keys(project) if keys is None else keys
    return [s for s in sections(project)
            if keys.get(section_id(s[0], s[1]), {}).get("hash") != text_hash(s[2])]


# --- matching ------------------------------------------------------------------------------------------------

def _score(query: list[str], keys: list[list[str]], names: set[str], text: list[str], common: set[str]) -> tuple[int, bool]:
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


def find(project, query_words: list[str]) -> tuple[list[tuple[int, str, str | None, str]], bool, list]:
    """Matches best first as (score, area, tag, text), whether they are weak (text only), and every section
    with a score (for stats)."""
    query = list(dict.fromkeys(words(" ".join(query_words))))
    if not query or len(query) > 2:
        raise EchoError("search takes one or two words")
    keys = load_keys(project)
    secs = sections(project)
    def fresh(a, t, text):  # keys of an older text do not count; names and text still match
        k = keys.get(section_id(a, t), {})
        return [words(x) for x in k.get("keys", [])] if k.get("hash") == text_hash(text) else []
    split = {section_id(a, t): fresh(a, t, text) for a, t, text in secs}
    counts: dict[str, int] = {}
    for ks in split.values():
        for w in {w for k in ks for w in k}:
            counts[w] = counts.get(w, 0) + 1
    common = {w for w, n in counts.items() if len(secs) >= 4 and n > COMMON_KEY * len(secs)}
    scored, any_score = [], []
    for i, (a, t, text) in enumerate(secs):
        names = set(words(a.replace(".", " ") + " " + (t or "")))
        s, strong = _score(query, split[section_id(a, t)], names, words(text), common)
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


def render(project, query_words: list[str], hits: list, weak: bool) -> str:
    q = " ".join(query_words)
    if not hits:
        tree = project.areas()
        roots = "".join(f"- `{a}`: {tree.description(a)}\n" for a in tree.roots()) or "(none)\n"
        return f'nothing found for "{q}"; areas:\n{roots}'
    full, listed, lines = [], [], 0
    for h in hits:
        n = limits.count(h[3]) + 2
        if len(full) < FULL and lines + n <= limits.LINES:
            full.append(h)
            lines += n
        else:
            listed.append(h)
    out = f'# search: "{q}"' + (" (weak: the words are only in the texts)" if weak else "") + "\n"
    areas = list(dict.fromkeys(a for _, a, _, _ in full))  # grouped by area, the best area first
    for area in areas:
        out += f"\n# area: {'any area' if area == ALL else area}\n"
        mine = sorted((h for h in full if h[1] == area), key=lambda h: h[2] is not None)  # common text first
        for _, _, t, text in mine:
            out += ("" if t is None else f"\n## tag: {t}\n") + text + "\n"
    if listed:
        out += "\nmore:\n" + "".join(
            f"- {a} / {t or 'common'}: {' '.join(text.split())[:80]}\n" for _, a, t, text in listed)
        out += "run `python _echo/echo.py prompt --area A --tag T` for the rest\n"
    return out


def search(project, query_words: list[str], count: bool = True) -> str:
    hits, weak, found = find(project, query_words)
    if count:
        from .stats import log_search
        log_search(project, [w.lower() for w in query_words], found)
    return render(project, query_words, hits, weak)


# --- keys ----------------------------------------------------------------------------------------------------

def parse_keys(output: str) -> list[str]:
    m = re.findall(r"<<<KEYS\n(.*?)\nKEYS>>>", output.replace("\r\n", "\n"), re.S)
    if not m:
        return []
    keys = []
    for line in m[-1].split("\n"):
        k = " ".join(line.strip().strip("-*`").lower().split())
        if k and len(k.split()) <= 2 and k not in keys:
            keys.append(k)
    return keys[:MAX_KEYS]


def _agents():
    try:
        import agents
    except ImportError:
        raise EchoError("`keys` runs a model through the `agents` bundle: "
                        "`python _echo/echo.py bundle install agents`") from None
    return agents


def key_message(project, area: str, tag: str | None, text: str) -> str:
    """What the model reads after the keys prompt."""
    desc = project.areas().description(area) if area != ALL else "any area"
    tdesc = project.tags().description(tag) if tag else "the area's common text"
    return f"area: {area} ({desc})\ntag: {tag or 'common'} ({tdesc})\ntext:\n{text}"


def section_text(project, area: str, tag: str | None) -> str:
    return next((x for a, t, x in sections(project) if (a, t) == (area, tag)), "")


def save_keys(project, area: str, tag: str | None, text: str, got: list[str]) -> None:
    write_text(section_keys_path(project, area, tag),
               json.dumps({"hash": text_hash(text), "keys": got}, ensure_ascii=False, indent=1, sort_keys=True) + "\n")


def make_keys(project, everything: bool = False, backend: str = "claude", model: str = "haiku",
              parallel: int = 8, batch=None) -> dict:
    """Writes keys for stale sections (all with `everything`). `batch(jobs, parallel)` runs the agents (default:
    the agents bundle); returns {"made", "failed", "stale"}."""
    keys = load_keys(project)
    secs = sections(project)
    todo = secs if everything else stale(project, keys)
    live = {section_id(a, t) for a, t, _ in secs}
    keys = {k: v for k, v in keys.items() if k in live}
    made = failed = 0
    if todo:
        tmp = Path(tempfile.mkdtemp(prefix="echo-keys-"))
        try:
            jobs = []
            for i, (a, t, text) in enumerate(todo):
                jobs.append({"id": str(i), "backend": backend, "model": model, "prompt_file": str(PROMPT),
                             "message": key_message(project, a, t, text),
                             "cwd": str(tmp), "log": str(tmp / f"{i}.log")})
            if batch is None:
                results, _ = _agents().batch(jobs, parallel, str(project.root))
            else:
                results = batch(jobs, parallel)
            by_id = {r["id"]: r for r in results}
            for j, (a, t, text) in zip(jobs, todo):
                log = Path(j["log"])
                got = parse_keys(log.read_text(encoding="utf-8", errors="replace")) if log.exists() else []
                if by_id.get(j["id"], {}).get("code") == 0 and got:
                    keys[section_id(a, t)] = {"hash": text_hash(text), "keys": got}
                    made += 1
                else:
                    failed += 1
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    save_all(project, keys)
    return {"made": made, "failed": failed, "stale": len(stale(project, keys))}
