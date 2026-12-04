import json
from datetime import datetime, timezone


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def append_event(project, event: str, sha: str, **fields) -> None:
    record = {"time": now(), "event": event, "sha": sha, **fields}
    project.history_path.parent.mkdir(parents=True, exist_ok=True)
    with project.history_path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
