"""Selection, bounded retries and the evidence for each requested entry and validator."""
import re
import subprocess
from contextlib import closing
from pathlib import Path, PurePosixPath

from echo.api import Api, EchoError
from echo_ext.gates import gates
from echo_ext.matt_flow import flow


def request(entries, validators):
    if not isinstance(validators, list) or not validators or not all(
            isinstance(v, str) and v.strip() for v in validators):
        raise EchoError("validators must be a nonempty list of names")
    if not isinstance(entries, list) or not entries:
        raise EchoError("entries must be a nonempty list of files")
    seen = set()
    for entry in entries:
        path = entry.get("path") if isinstance(entry, dict) else None
        if (not isinstance(path, str) or not path or path in seen or path == "." or "\\" in path
                or "\0" in path or ":" in path or PurePosixPath(path).is_absolute()
                or ".." in PurePosixPath(path).parts or str(PurePosixPath(path)) != path):
            raise EchoError(f"expected a distinct project-relative file path, got {path!r}")
        seen.add(path)
        ranges = entry.get("ranges")
        if ranges is not None and (not isinstance(ranges, list) or not ranges or not all(
                isinstance(r, list) and len(r) == 2 and all(type(n) is int for n in r)
                and 1 <= r[0] <= r[1] <= 999999999 for r in ranges)):
            raise EchoError(f"{path}: ranges must be null or a list of [first, last] line numbers")
    return {"entries": entries, "validators": list(dict.fromkeys(validators))}


def spec(entry):
    lines = ",".join(f"{a}-{b}" for a, b in entry.get("ranges") or [])
    return entry["path"] + (":" + lines if lines else "")


def run(api, cwd: Path, selection, base=None):
    """Keep the original ranges on untouched files. Recheck changed files in full, even outside the pick."""
    names = set()
    if base:
        diff = subprocess.run(["git", "diff", "--name-only", "-z", "--no-renames", base, "--"],
                              cwd=cwd, capture_output=True)
        if diff.returncode:
            raise flow.FlowError(diff.stderr.decode("utf-8", "replace"))
        names = set(diff.stdout.decode("utf-8", "surrogateescape").split("\0"))
    paths = []
    for entry in selection["entries"]:
        path = entry["path"]
        if path in names:
            continue
        if (cwd / path).is_dir():
            raise flow.FlowError(f"{path} is a directory, expected one file")
        paths.append(spec(entry))
    with closing(api.scope(cwd)) as scope:
        for _ in range(2):
            try:
                doc = gates.run(Api(scope, "gates"), paths, only=selection["validators"], changed_from=base)
            except EchoError as e:
                doc = {"exit": gates.INCOMPLETE, "unchecked": [{"why": str(e)}], "violations": [],
                       "entries": [], "validators": []}
            if doc["exit"] != gates.INCOMPLETE:
                break
    return doc


def reason(doc):
    return "\n".join(f"{u.get('validator') or 'gates'} {u.get('path') or ''}: {u['why']}"
                     for u in doc["unchecked"])


def identity(v):
    return v["validator"], v["path"], v.get("line"), v["kind"]


def exceptions(task, findings):
    """Only an explicit line in the result can explain one numbered finding."""
    reasons = {}
    for line in flow.section(task, "result").splitlines():
        m = re.fullmatch(r"false (\d+):\s*(\S.*)", line.strip())
        if m and 1 <= int(m[1]) <= len(findings):
            reasons[identity(findings[int(m[1]) - 1])] = m[2]
    return reasons


def outcomes(selection, initial, proof=None):
    """An unchecked pair or one still awaiting a fix never advances a caller's coverage."""
    rows = []
    checked = {e["path"] for e in initial["entries"]} if initial else set()
    for entry in selection["entries"]:
        for name in selection["validators"]:
            path = entry["path"]
            row = {**entry, "validator": name, "outcome": "not checked"}
            rows.append(row)
            if not initial:
                continue
            missed = [u for u in initial["unchecked"] if u.get("validator") in (None, name)
                      and u.get("path") in (None, path, spec(entry))]
            if missed:
                row["why"] = [u["why"] for u in missed]
                continue
            if name not in initial["validators"] or path not in checked:
                continue
            found = [v for v in initial["violations"] if (v["path"], v["validator"]) == (path, name)]
            if not found:
                row["outcome"] = "clean"
            elif proof:
                false = [v for v in proof["false"] if (v["path"], v["validator"]) == (path, name)]
                row["false"] = false
                row["outcome"] = "false" if len(false) == len(found) else "fixed"
    return rows
