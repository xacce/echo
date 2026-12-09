import hashlib
import json
from datetime import datetime, timezone


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def event_file(project, record: dict):
    """`history/<time>-<hash>.json`: the name comes from the event itself, so the same event always lands in the
    same file (moving the old journal twice adds nothing) and two branches never write one file."""
    text = json.dumps(record, ensure_ascii=False, sort_keys=True)
    stamp = "".join(c for c in str(record.get("time", "")) if c.isdigit())[:20] or "0"
    return project.history_dir / f"{stamp}-{hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]}.json"


def write_event(project, record: dict) -> None:
    p = event_file(project, record)
    if p.exists():
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")


def append_event(project, event: str, sha: str, **fields) -> None:
    # microseconds: events of one second keep their order, the journal being files read back by time
    time = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    write_event(project, {"time": time, "event": event, "sha": sha, **fields})


def events(project) -> list[dict]:
    """The whole journal, oldest first: the old `history.jsonl` lines and the `history/` files."""
    out = []
    if project.history_path.exists():
        out += [json.loads(l) for l in project.history_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    if project.history_dir.is_dir():
        out += [json.loads(p.read_text(encoding="utf-8")) for p in sorted(project.history_dir.glob("*.json"))]
    return sorted(out, key=lambda r: (str(r.get("time", "")), r.get("line", 0)))
