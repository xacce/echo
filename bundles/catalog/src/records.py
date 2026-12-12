"""Hints and requests (store `records`, one file per record): what an agent proposes, the owner applies with a
change made `--ref <id>` (the only way a record becomes applied) or rejects."""
import json
import secrets
from datetime import datetime, timezone

from . import dictionary

DECISIONS = ("applied", "rejected")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _store(api):
    return api.store("records")


def _head(api, sha: str | None) -> str:
    if sha:
        full = api.git("rev-parse", "--verify", "-q", f"{sha}^{{commit}}", check=False)
        if not full:
            raise api.EchoError(f"no commit {sha!r}")
        return full
    head = api.git("rev-parse", "--verify", "-q", "HEAD", check=False)
    if not head:
        raise api.EchoError("no commit yet: a record is bound to one; commit first or give --sha")
    return head


def _uncommitted(api) -> list[str]:
    out = api.git("status", "--porcelain", "--untracked-files=all")
    return sorted({line[3:].split(" -> ")[-1].strip('"') for line in out.splitlines() if line.strip()})


def _new_id(api) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    while True:
        rid = f"{stamp}-{secrets.token_hex(2)}"
        if not (_store(api).path / f"{rid}.json").exists():
            return rid


def _save(api, record: dict) -> None:
    _store(api).write(f"{record['id']}.json", json.dumps(record, ensure_ascii=False, indent=1) + "\n")


def _create(api, kind, areas, tags, text, name, sha) -> dict:
    uncommitted = [] if sha else _uncommitted(api)  # work behind a record is often not committed yet
    record = {"id": _new_id(api), "kind": kind, "areas": list(areas), "tags": list(tags), "text": text, "name": name,
              "sha": _head(api, sha), "uncommitted": uncommitted, "created": now(), "status": "open",
              "resolution": None}
    _save(api, record)
    return record


def add_hint(api, cat, areas: list[str], tags: list[str], text: str, sha: str | None = None) -> dict:
    if not areas and not tags:
        raise api.EchoError("a hint needs at least one --area or --tag")
    for a in areas:
        if not cat.areas.is_active(a):
            raise api.EchoError(f"unknown area {a!r}")
    for t in tags:
        if not cat.tags.is_active(t):
            raise api.EchoError(f"unknown tag {t!r}")
    if not text.strip():
        raise api.EchoError("the hint's text is empty")
    return _create(api, "hint", areas, tags, text, None, sha)


def add_request(api, cat, kind: str, name: str, reason: str, sha: str | None = None) -> dict:
    bad = dictionary.name_problem(name, kind)
    if bad:
        raise api.EchoError(bad)
    if (cat.areas if kind == "area" else cat.tags).is_active(name):
        raise api.EchoError(f"{kind} {name!r} already exists")
    return _create(api, kind, [], [], reason, name, sha)


def load(api, rid: str) -> dict:
    p = _store(api).path / f"{rid}.json"
    if not p.is_file():
        raise api.EchoError(f"no record {rid}")
    return json.loads(p.read_text(encoding="utf-8"))


def listing(api, everything: bool = False) -> list[dict]:
    recs = [json.loads(p.read_text(encoding="utf-8")) for p in _store(api).path.glob("*.json")]
    recs.sort(key=lambda r: (r["created"], r["id"]))
    return recs if everything else [r for r in recs if r["status"] == "open"]


def resolve(api, rid: str, decision: str, comment: str) -> dict:
    if decision not in DECISIONS:
        raise api.EchoError(f"decision: one of {', '.join(DECISIONS)}")
    record = load(api, rid)
    if record["status"] != "open":
        raise api.EchoError(f"record {rid} is already {record['status']}")
    record["status"] = decision
    record["resolution"] = {"decision": decision, "comment": comment, "sha": _head(api, None), "time": now()}
    _save(api, record)
    return record


def apply_ref(api, ref: str | None, what: str) -> None:
    """A change made with `--ref <id>` applies that open record."""
    rid = (ref or "").removeprefix("hint:")
    if rid and (_store(api).path / f"{rid}.json").is_file() and load(api, rid)["status"] == "open":
        resolve(api, rid, "applied", what)
