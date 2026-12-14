"""Portable visible turns. Only allow-listed fields cross an adapter boundary."""
import json
import uuid
from collections import Counter, defaultdict, deque
from itertools import islice
from datetime import datetime, timezone
from pathlib import Path


KINDS = {"shell", "read", "edit", "write", "search", "other"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def text(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def tool(key, name, args):
    kind = {"bash": "shell", "shell_command": "shell", "exec_command": "shell", "local_shell_call": "shell",
            "read_file": "read", "apply_patch": "edit", "multiedit": "edit", "write_file": "write",
            "grep": "search", "glob": "search", "websearch": "search"}.get(name.lower(), name.lower())
    return {"role": "tool_call", "id": key, "kind": kind if kind in KINDS else "other",
            "tool": name, "input": text(args)}


def normalize(row, limit):
    role = row["role"]
    if role in ("user", "assistant", "note") and isinstance(row["text"], str):
        result = {"role": role, "text": row["text"]}
        if role != "note":
            result["at"] = row.get("at") if isinstance(row.get("at"), str) else now()
        return result
    key = row["id"]
    if not isinstance(key, str) or not key:
        raise ValueError("invalid tool id")
    if role == "tool_call" and isinstance(row["tool"], str):
        result = tool(key, row["tool"], row["input"])
        if row.get("kind") in KINDS:
            result["kind"] = row["kind"]
        return result
    if role == "tool_result":
        output = text(row["output"])
        result = {"role": role, "id": key, "output": output[:limit]}
        if row.get("cut") or len(output) > limit:
            result["cut"] = True
        return result
    raise ValueError("unrecognized history entry")


def read(path, convert=None, invalid=None):
    """A broken final line after a killed process must not hide earlier work."""
    with Path(path).open(encoding="utf-8-sig", errors="replace") as stream:
        for line in stream:
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError()
                if convert:
                    yield from convert(row)
                else:
                    yield row
            except (TypeError, ValueError, KeyError, AttributeError):
                if invalid:
                    invalid()


def write(path, rows, limit, invalid=None):
    with path.open("x", encoding="utf-8") as out:
        for row in rows:
            try:
                turn = normalize(row, limit)
            except (TypeError, ValueError, KeyError, AttributeError):
                if invalid:
                    invalid()
                continue
            print(json.dumps(turn), file=out)
    return path


def export(inst, rows):
    directory = Path(inst.get("_history_dir") or inst["home"])
    directory.mkdir(parents=True, exist_ok=True)
    return write(directory / (uuid.uuid4().hex + ".jsonl"), rows, inst.get("_output_chars", 16000),
                 inst.get("_invalid"))


def signature(row):
    # Timestamps can be supplied by the normalizer when a CLI omits them.
    return json.dumps({k: v for k, v in row.items() if k != "at"}, sort_keys=True)


def actions(rows):
    return Counter(signature(row) for row in rows if row.get("role") in ("assistant", "tool_call"))


def extends(part, latest, skip):
    """The same native session must still contain the previously exported turns."""
    with Path(part).open(encoding="utf-8") as stream:
        for prior in islice(read(latest), skip, None):
            if prior["role"] != "note":
                line = stream.readline()
                if not line or signature(json.loads(line)) != signature(prior):
                    return False
    return True


def native_rows(path):
    """Keep complete tool pairs. Never ask a recipient to execute a dangling call."""
    rows = list(read(path))
    pending = defaultdict(deque)
    paired = {}
    used = set()
    for i, row in enumerate(rows):
        if row["role"] == "tool_call":
            pending[row["id"]].append(i)
        elif row["role"] == "tool_result" and pending[row["id"]]:
            key = row["id"]
            index = pending[key].popleft()
            if key in used:
                key = "call_" + uuid.uuid4().hex
            used.add(key)
            paired[index] = paired[i] = key
    for i, row in enumerate(rows):
        if row["role"] == "note":
            continue
        if i in paired:
            yield dict(row, id=paired[i])
        elif row["role"] == "tool_call":
            yield {"role": "assistant", "text": "Interrupted tool call: " + text(row)}
        elif row["role"] != "tool_result":
            yield row


def stage(inst, path, records):
    """The client publishes the private copy only after revalidating the target."""
    if "_stage_dir" in inst:
        inst["_publication"] = str(path.relative_to(inst["home"]))
        path = Path(inst["_stage_dir"]) / "native.jsonl"
    native(path, records)


def native(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as out:
        try:
            for row in records:
                print(json.dumps(row), file=out)
        except BaseException:
            out.close()
            path.unlink(missing_ok=True)
            raise
