"""The analysis JSONL contract. Validate evidence against project files, including context outside asked lines."""
import json
import re
from pathlib import Path

TYPES = {"problem": ("grade", "kind", "path", "line", "check", "source", "reachable", "why"),
         "finding": ("path", "line", "check", "what"),
         "keep": ("path", "line", "check", "reason"),
         "summary": ("candidates", "problems", "keep", "normal", "findings")}
TEXT = ("reachable", "why", "what", "reason")
ADVICE = re.compile(r"\b(should|consider|recommend\w*|suggest\w*|better to|ought to|it is advisable)\b", re.I)
LIMITS = {"keep": 10, "finding": 10}
WINDOW = 2
# What stands for a field's value in the records an agent is shown; the counts of the summary are 0.
SHOWN = {"grade": "<grade>", "kind": "<kind>", "path": "<file>", "line": 12, "check": "<the code at line>",
         "source": "<source>", "reachable": "<how the code gets there, from what input>", "why": "<what goes wrong>",
         "what": "<what goes wrong>", "reason": "<why it is right as it is>"}


def contract(schema: dict) -> str:
    """What read() takes, told to the agent with every job: a prompt says only what to look for."""
    def shown(type_):
        return json.dumps({"type": type_, **{k: SHOWN.get(k, 0) for k in TYPES[type_]}})

    def one_of(key):
        return f"{key}: one of {json.dumps(schema[key + 's'], ensure_ascii=False)}"

    returns = schema.get("returns_kinds")
    return "\n".join([
        "OUT is JSON Lines, read by a script: every line is one JSON object, nothing else is in the file. A record "
        "with a missing, empty or other field is rejected. The records and their fields:",
        *map(shown, TYPES),
        f"problem: what the task asks for, one record per place. {one_of('grade')}, the gravest first. "
        f"{one_of('kind')}. {one_of('source')}.",
        *([f"A problem of the kinds {json.dumps(returns, ensure_ascii=False)}, and no other, also has the field "
           '"returns": a list of at least 2 failing exits, each a line number in path or a "path:line" string.']
          if returns else []),
        f"finding: another real defect you noticed, at most {LIMITS['finding']}. keep: a place that looks like a "
        f"problem and is none, at most {LIMITS['keep']}. Both may be absent.",
        "summary: exactly one, the last line, required also when nothing was found. Its integers: candidates (places "
        "you judged), problems, keep, normal (places with no record), findings.",
        "path: a file of OWN as it is written there. line: an integer. check: copied verbatim from the file at line; "
        f"a part may be replaced by ..., what remains must stand within {WINDOW} lines of line.",
        "Every other text field is one sentence that states facts. A record that gives advice (should, consider, "
        "recommend, suggest, better to, ought to, it is advisable) is rejected."])


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s)


class Source:
    def __init__(self, root: Path, files: set[str]):
        self.files = files
        self.root, self.cache = root, {}

    def lines(self, rel: str):
        if rel not in self.files:
            return None
        if rel not in self.cache:
            f = self.root / rel
            if f.is_file():
                with f.open(encoding="utf-8", errors="replace", newline="\n") as stream:
                    self.cache[rel] = stream.readlines()
            else:
                self.cache[rel] = None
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
        elif isinstance(x, str) and re.fullmatch(r"[^:]+:\d{1,12}", x):
            rel, line = x.rsplit(":", 1)
            line = int(line)
        else:
            return f"bad returns entry {x!r}"
        ls = src.lines(rel.replace("\\", "/"))
        if ls is None or not 1 <= line <= len(ls):
            return f"returns entry {x!r} points nowhere"
    return None


def validate(rec: dict, schema: dict, src: Source, own):
    t = rec.get("type")
    fields = TYPES.get(t) if isinstance(t, str) else None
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
        return None if all(type(rec[k]) is int for k in fields) else "summary values must be ints"
    if any(not isinstance(rec[k], str) or not rec[k].strip() for k in fields if k != "line"):
        return "expected nonempty text fields"
    if type(rec["line"]) is not int:
        return "line must be int"
    rec["path"] = rec["path"].replace("\\", "/")
    if rec["path"] not in own:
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


def read(output: Path, schema, src, own):
    """Return all valid problems, rejection diagnostics and reasons to retry this job."""
    if not output.is_file():
        return [], [], ["no output file"]
    with output.open(encoding="utf-8-sig", errors="replace", newline="\n") as stream:
        return _read(stream, schema, src, own)


def _read(stream, schema, src, own):
    problems, rejected, errors = [], [], []
    summary = False
    seen = dict.fromkeys(LIMITS, 0)
    accepted = 0
    for n, raw in enumerate(stream, 1):
        if not raw.strip():
            continue
        try:
            rec = json.loads(raw)
        except (ValueError, RecursionError):
            rejected.append(f"{n}: not JSON")
            continue
        err = validate(rec, schema, src, own) if isinstance(rec, dict) else "not an object"
        if err:
            rejected.append(f"{n}: {err}")
            continue
        kind = rec["type"]
        if kind == "summary":
            summary = True
            continue
        if kind in seen:
            seen[kind] += 1
            if seen[kind] > LIMITS[kind]:
                rejected.append(f"{n}: over {LIMITS[kind]} {kind} records")
                continue
        accepted += 1
        if kind == "problem":
            problems.append({k: rec[k] for k in ("path", "line", "grade", "kind", "why")})
    if not summary:
        errors.append("no summary record")
    if len(rejected) > accepted:
        errors.append(f"rejected {len(rejected)} of {len(rejected) + accepted} records ({rejected[0]})")
    return problems, rejected, errors
