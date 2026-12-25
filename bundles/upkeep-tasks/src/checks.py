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


def attempt(api, cwd, paths, validators, base):
    with closing(api.scope(cwd)) as scope:
        try:
            return gates.run(Api(scope, "gates"), paths, only=validators, changed_from=base)
        except EchoError as e:
            return {"exit": gates.INCOMPLETE, "unchecked": [{"why": str(e)}], "violations": [],
                    "entries": [], "validators": [], "coverage": {}}


def run(api, cwd: Path, selection, base=None, aliases=None):
    """Keep the original ranges on untouched files. Recheck changed files in full, even outside the pick."""
    head = flow.git("rev-parse", "HEAD", cwd=cwd)
    branch = flow.branch_of(cwd)
    if flow.dirty(cwd):
        raise flow.FlowError("the validator input has uncommitted changes")
    if aliases is None:
        aliases = gates.canonical(cwd, [e["path"] for e in selection["entries"]])
    names = set()
    if base:
        diff = subprocess.run(["git", "diff", "--name-only", "-z", "--no-renames", base, "--"],
                              cwd=cwd, capture_output=True)
        if diff.returncode:
            raise flow.FlowError(diff.stderr.decode("utf-8", "replace"))
        names = set(diff.stdout.decode("utf-8", "surrogateescape").split("\0"))
    paths = []
    for entry in selection["entries"]:
        path = aliases.get(entry["path"], entry["path"])
        if path in names:
            continue
        if (cwd / path).is_dir():
            raise flow.FlowError(f"{path} is a directory, expected one file")
        paths.append(spec({**entry, "path": path}))
    validators = selection["validators"]
    first = None
    for index in range(2):
        doc = attempt(api, cwd, paths, validators, base)
        for name, handlers in doc.get("handlers", {}).items():
            if len(handlers) > 1:
                doc["unchecked"].append({"validator": name, "why": "ambiguous validator: " + ", ".join(handlers)})
                doc.update(exit=gates.INCOMPLETE, result="incomplete")
        moved = flow.branch_of(cwd) != branch or flow.git("rev-parse", "HEAD", cwd=cwd) != head
        if moved or flow.dirty(cwd):
            # Only the disposable scan checkout can be restored. Never reset a repair agent's branch.
            doc["unchecked"].append({"why": f"validator changed the checkout at {head}"})
            doc.update(exit=gates.INCOMPLETE, result="incomplete")
            doc["coverage"] = {}
            if moved or base or index:
                break
            flow.git("restore", "--source", head, "--staged", "--worktree", "--", ".", cwd=cwd)
            if flow.dirty(cwd):
                doc["unchecked"].append({"why": "could not restore the clean scan input"})
                break
            first = doc
            continue
        if doc["exit"] != gates.INCOMPLETE or index:
            break
        first = doc
        missing = {u.get("validator") for u in doc["unchecked"]}
        if missing and missing <= set(validators):
            validators = sorted(missing)
    if first:
        retain(doc, first)
        doc["validators"] = sorted(set(first["validators"]) | set(doc["validators"]))
        doc["coverage"] = {**{k: v for k, v in first["coverage"].items() if k not in validators},
                           **doc["coverage"]}
    doc["reports"] = [run["report"] for run in (first, doc) if run and "report" in run]
    doc["aliases"] = aliases
    return doc


def retain(doc, previous):
    """Keep all findings from earlier attempts on the same input."""
    doc["violations"] = gates.merged(previous["violations"] + doc["violations"])
    if doc["violations"] and not doc["unchecked"]:
        doc.update(exit=gates.VIOLATIONS, result="violations")


def inputs(v):
    return v.get("inputs", [v["path"]])


def recheck_selection(selection, aliases, findings, additional, cwd):
    """A later finding can lie outside an original range even after its file leaves the diff."""
    whole = {p for v in additional for p in inputs(v)}
    entries = []
    for entry in selection["entries"]:
        path = aliases.get(entry["path"], entry["path"])
        entries.append({**entry, "ranges": None} if path in whole else entry)
    requested = {aliases.get(e["path"], e["path"]) for e in entries}
    extra = {p for v in findings for p in inputs(v) if p not in requested and (cwd / p).is_file()}
    return {**selection, "entries": entries + [{"path": p} for p in sorted(extra)]}


def same_subject(cwd, old, current, previous_tree, tree):
    """A location can be reused after editing. Never transfer an exception to different code."""
    if old["grade"] != current["grade"]:
        return False
    if tree == previous_tree:
        return True
    line = current.get("line")
    if not line:
        return old["why"] == current["why"]
    path = current["path"]
    before = subprocess.run(["git", "cat-file", "blob", f"{previous_tree}:{path}"], cwd=cwd,
                            capture_output=True)
    if before.returncode or not (cwd / path).is_file():
        return False
    a = before.stdout.splitlines()
    b = (cwd / path).read_bytes().splitlines()
    return line <= min(len(a), len(b)) and a[line - 1] == b[line - 1]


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
            reasons[int(m[1])] = m[2]
    return reasons


def outcomes(selection, initial, proof, unchecked):
    """An unchecked pair or one still awaiting a fix never advances a caller's coverage."""
    rows = []
    checked = {e["path"] for e in initial["entries"]} if initial else set()
    coverage = {name: set(paths) for name, paths in (initial or {}).get("coverage", {}).items()}
    if initial and "coverage" not in initial:
        coverage = dict.fromkeys(initial["validators"], checked)
    for entry in selection["entries"]:
        for name in selection["validators"]:
            path = entry["path"]
            row = {**entry, "validator": name, "outcome": "not checked"}
            rows.append(row)
            if not initial:
                continue
            path = initial.get("aliases", {}).get(path, path)
            missed = [u for u in unchecked if u.get("validator") in (None, name)
                      and u.get("path") in (None, path, spec({**entry, "path": path}))]
            if missed:
                row["why"] = [u["why"] for u in missed]
                continue
            found = [v for v in initial["violations"] if v["validator"] == name and path in inputs(v)]
            false = [v for v in proof["false"] if v["validator"] == name and path in inputs(v)] if proof else []
            if false:
                row["false"] = false
            fixed = [v for v in proof.get("fixed", []) if v["validator"] == name and path in inputs(v)] if proof else []
            if fixed:
                row["fixed"] = fixed
                row["outcome"] = "fixed"
            elif found and proof and "fixed" not in proof and set(map(identity, found)) - set(map(identity, false)):
                row["outcome"] = "fixed"
            elif false:
                row["outcome"] = "false"
            elif not found and path in coverage.get(name, ()):
                row["outcome"] = "clean"
    return rows
