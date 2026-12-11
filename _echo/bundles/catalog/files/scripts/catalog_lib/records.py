import json
import secrets
from datetime import datetime, timezone

from echo_lib.errors import EchoError, check_name
from echo_lib.gitinfo import head_sha, uncommitted_files, verify_sha
from echo_lib.history import append_event, now
from echo_lib.project import write_text

DECISIONS = ("applied", "rejected")


def _new_id(project) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    while True:
        rid = f"{stamp}-{secrets.token_hex(2)}"
        if not (project.hints_dir / f"{rid}.json").exists():
            return rid


def _save(project, record: dict) -> None:
    write_text(project.hints_dir / f"{record['id']}.json", json.dumps(record, ensure_ascii=False, indent=1) + "\n")


def _create(project, kind, areas, tags, text, name, sha) -> dict:
    # work behind a hint is usually not committed yet: HEAD alone does not show it
    uncommitted = [] if sha else uncommitted_files(project.root)
    sha = verify_sha(project.root, sha) if sha else head_sha(project.root)
    record = {
        "id": _new_id(project), "kind": kind, "areas": list(areas), "tags": list(tags),
        "text": text, "name": name, "sha": sha, "uncommitted": uncommitted,
        "created": datetime.now(timezone.utc).isoformat(timespec="microseconds"), "status": "open", "resolution": None,
    }
    _save(project, record)
    append_event(project, "created", sha, id=record["id"], kind=kind)
    return record


def add_hint(project, areas: list[str], tags: list[str], text: str, sha: str | None = None) -> dict:
    if not areas and not tags:
        raise EchoError("hint needs at least one area or tag")
    known_areas, known_tags = project.areas(), project.tags()
    for a in areas:
        if not known_areas.is_active(a):
            raise EchoError(f"unknown area {a!r}")
    for t in tags:
        if not known_tags.is_active(t):
            raise EchoError(f"unknown tag {t!r}")
    if not text.strip():
        raise EchoError("hint text is empty")
    return _create(project, "hint", areas, tags, text, None, sha)


def add_request(project, kind: str, name: str, reason: str, sha: str | None = None) -> dict:
    if kind not in ("area", "tag"):
        raise EchoError(f"bad request kind {kind!r}")
    check_name(name, kind)
    d = project.areas() if kind == "area" else project.tags()
    if d.is_active(name):
        raise EchoError(f"{kind} {name!r} already exists")
    return _create(project, kind, [], [], reason, name, sha)


def _load(project, rid: str) -> dict:
    p = project.hints_dir / f"{rid}.json"
    if not p.exists():
        raise EchoError(f"record not found: {rid}")
    return json.loads(p.read_text(encoding="utf-8"))


def list_records(project, all_: bool = False) -> list[dict]:
    if not project.hints_dir.exists():
        return []
    records = [json.loads(p.read_text(encoding="utf-8")) for p in project.hints_dir.glob("*.json")]
    records.sort(key=lambda r: (r["created"], r["id"]))
    return records if all_ else [r for r in records if r["status"] == "open"]


def resolve(project, rid: str, decision: str, comment: str) -> dict:
    if decision not in DECISIONS:
        raise EchoError(f"decision must be one of {DECISIONS}")
    record = _load(project, rid)
    if record["status"] != "open":
        raise EchoError(f"record {rid} is already {record['status']}")
    sha = head_sha(project.root)
    record["status"] = decision
    record["resolution"] = {"decision": decision, "comment": comment, "sha": sha, "time": now()}
    _save(project, record)
    append_event(project, "resolved", sha, id=rid, decision=decision, comment=comment)
    return record


def apply_ref(project, ref: str | None, what: str) -> None:
    """A knowledge, area or tag change made with `--ref <record id>` (or `hint:<id>`) applies that open record: the
    only way a record becomes applied, so an applied record always has its change in knowledge."""
    rid = (ref or "").removeprefix("hint:")
    if not rid or not (project.echo_dir / "hints" / f"{rid}.json").exists():
        return
    if _load(project, rid)["status"] == "open":
        resolve(project, rid, "applied", what)
