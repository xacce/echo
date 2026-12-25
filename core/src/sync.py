"""`sync`: the agent files of a worktree, from core:sync contributions (spec/points.md).

Registry `<git-dir>/echo/sync.json`: {path: {"whole": sha, "by": contribution} | {"fragments": {marker or json key:
sha}, "by": {marker or json key: contribution}}}; a record of core before api 2 has no `by`. A file or fragment echo
wrote and someone else changed since, a file or a JSON key echo would take that holds something else: sync refuses and
names it. Whole files, and the files of fragments git does not track, go to info/exclude.

A project that turned agent files off (core's setting `agent_files`) has them left alone: what agents wrote here before
is neither checked nor removed, its records stay as they are.
"""
import json
from pathlib import Path

from . import build, stores
from .host import git
from .errors import EchoError

EXCLUDE_MARK = "# echo: sync"
AGENT_FILES_ID = "agents:agent-files"  # the contribution core's setting `agent_files` is about
LEFT = "sync: agent files are off, left as they are:"


def _sha(text: str) -> str:
    return build.sha(text.encode("utf-8"))


def _block(marker: str, text: str) -> str:
    return f"<!-- echo:{marker} -->\n{text.rstrip()}\n<!-- /echo:{marker} -->\n"


def _find_block(body: str, marker: str) -> tuple[int, int] | None:
    start = body.find(f"<!-- echo:{marker} -->")
    if start < 0:
        return None
    end_mark = f"<!-- /echo:{marker} -->"
    end = body.find(end_mark, start)
    if end < 0:
        raise EchoError(f"block {marker} has no end mark")
    end += len(end_mark)
    if body[end:end + 1] == "\n":
        end += 1
    return start, end


def _json_get(doc: dict, key: list[str]):
    for k in key:
        if not isinstance(doc, dict) or k not in doc:
            return None
        doc = doc[k]
    return doc


def _json_set(doc: dict, key: list[str], value) -> None:
    for k in key[:-1]:
        doc = doc.setdefault(k, {})
    if value is None:
        doc.pop(key[-1], None)
    else:
        doc[key[-1]] = value


def _there(p: Path, path: str, key: str) -> bool:
    """Whether the fragment is still in the file; one that cannot be read counts as there."""
    try:
        return p.is_file() and _current_fragment(path, p.read_text(encoding="utf-8"), key) is not None
    except (EchoError, ValueError):
        return True


def _left(root: Path, registry: dict, wanted_files: dict, wanted_frags: dict) -> dict[str, dict]:
    """The records of `registry` sync leaves alone when agent files are off: agents' own, and those of an older core,
    which do not say whose they are; only what is still there and nothing in the set writes now."""
    out = {}
    for path, rec in registry.items():
        if path in wanted_files:
            continue
        if "whole" in rec:
            if path not in wanted_frags and rec.get("by") in (None, AGENT_FILES_ID) and (root / path).is_file():
                out[path] = rec
            continue
        by = rec.get("by", {})
        keys = [k for k in rec["fragments"] if k not in wanted_frags.get(path, {})
                and by.get(k) in (None, AGENT_FILES_ID) and _there(root / path, path, k)]
        if keys:
            out[path] = {"fragments": {k: rec["fragments"][k] for k in keys}, "by": {k: by[k] for k in keys if k in by}}
    return out


def run(rt, api) -> int:
    root = rt.root
    reg_path = rt.git_dir / "echo" / "sync.json"
    registry = json.loads(reg_path.read_text(encoding="utf-8")) if reg_path.is_file() else {}
    wanted_files: dict[str, str] = {}
    wanted_frags: dict[str, dict[str, object]] = {}
    file_by: dict[str, str] = {}
    frag_by: dict[str, dict[str, str]] = {}
    results = api.point("core:sync").call({"worktree": str(root)})
    for cid, result in results:
        for f in (result or {}).get("files", []):
            if f["path"] in wanted_files:
                raise EchoError(f"{cid}: {f['path']} is given twice")
            wanted_files[f["path"]] = f["text"]
            file_by[f["path"]] = cid
        for fr in (result or {}).get("fragments", []):
            key = fr["marker"] if "marker" in fr else json.dumps(fr["json"])
            wanted_frags.setdefault(fr["path"], {})[key] = fr.get("text", fr.get("value"))
            frag_by.setdefault(fr["path"], {})[key] = cid
    off = not rt.settings("core")["agent_files"] and AGENT_FILES_ID not in [cid for cid, _ in results]
    left = _left(root, registry, wanted_files, wanted_frags) if off else {}
    left_keys = {path: rec.get("fragments", {}) for path, rec in left.items()}
    problems = []
    # refuse anything echo wrote that someone changed since
    for path, rec in registry.items():
        p = root / path
        if "whole" in rec:
            if path not in left and p.is_file() and _sha(p.read_text(encoding="utf-8")) != rec["whole"]:
                problems.append(f"{path}: changed since echo wrote it")
        else:
            body = p.read_text(encoding="utf-8") if p.is_file() else ""
            for key, sha in rec["fragments"].items():
                if key in left_keys.get(path, {}):
                    continue
                cur = _current_fragment(path, body, key)
                if cur is not None and _sha(cur) != sha:
                    problems.append(f"{path} ({key}): changed since echo wrote it")
    for path, text in wanted_files.items():
        p = root / path
        same = p.is_file() and p.read_text(encoding="utf-8", errors="replace") == text  # a checkout of what echo writes
        if path not in registry and p.exists() and not same:
            problems.append(f"{path}: exists and is not echo's")
    for path, want in wanted_frags.items():
        known = registry.get(path, {}).get("fragments", {})
        body = (root / path).read_text(encoding="utf-8") if (root / path).is_file() else ""
        for key, value in want.items():
            if not _is_json_key(key) or key in known:
                continue
            cur = _current_fragment(path, body, key)
            if cur is not None and cur != json.dumps(value, sort_keys=True):
                problems.append(f"{path} ({key}): holds a value that is not echo's")
    if problems:
        raise EchoError("sync refuses:\n  " + "\n  ".join(problems))
    new_reg: dict[str, dict] = dict(left)
    for path, text in wanted_files.items():
        stores.write_atomic(root / path, text.encode("utf-8"))
        new_reg[path] = {"whole": _sha(text), "by": file_by[path]}
    for path, rec in registry.items():
        if "whole" in rec and path not in wanted_files and path not in left and (root / path).is_file():
            (root / path).unlink()
    paths = set(wanted_frags) | {p for p, r in registry.items() if "fragments" in r}
    for path in sorted(paths):
        p = root / path
        old = registry.get(path, {}).get("fragments", {})
        want = wanted_frags.get(path, {})
        stay = left_keys.get(path, {})
        gone = [key for key in old if key not in want and key not in stay]
        if stay and not want and not gone:
            continue  # nothing of echo's to change in it: not even its line ends
        body = p.read_text(encoding="utf-8") if p.is_file() else ""
        for key in gone:
            body = _apply_fragment(path, body, key, None)
        written = {}
        for key, value in want.items():
            body = _apply_fragment(path, body, key, value)
            written[key] = _sha(_current_fragment(path, body, key) or "")
        if body or p.exists():
            stores.write_atomic(p, body.encode("utf-8"))
        if written:
            new_reg[path] = {"fragments": {**stay, **written},
                             "by": {**left.get(path, {}).get("by", {}), **frag_by[path]}}
    stores.write_atomic(reg_path, (json.dumps(new_reg, indent=1, sort_keys=True) + "\n").encode())
    in_part = sorted(p for p, r in new_reg.items() if "fragments" in r)
    whole = {p for p, r in new_reg.items() if "whole" in r}
    tracked = set(git(root, "ls-files", "--", *in_part).splitlines()) if in_part else set()
    _exclude(rt, sorted(whole | {p for p in in_part if p not in tracked}))
    print(f"sync: {len(wanted_files)} file(s), {sum(len(v) for v in wanted_frags.values())} fragment(s)")
    if left:
        print(f"{LEFT} {', '.join(sorted(left))} (written by echo before; delete by hand what you do not want)")
    return 0


def _is_json_key(key: str) -> bool:
    return key.startswith("[")


def _current_fragment(path: str, body: str, key: str) -> str | None:
    if _is_json_key(key):
        try:
            doc = json.loads(body) if body.strip() else {}
        except ValueError as e:
            raise EchoError(f"{path}: not JSON ({e})")
        v = _json_get(doc, json.loads(key))
        return None if v is None else json.dumps(v, sort_keys=True)
    span = _find_block(body, key)
    return None if span is None else body[span[0]:span[1]]


def _apply_fragment(path: str, body: str, key: str, value) -> str:
    if _is_json_key(key):
        try:
            doc = json.loads(body) if body.strip() else {}
        except ValueError as e:
            raise EchoError(f"{path}: not JSON ({e})")
        _json_set(doc, json.loads(key), value)
        return json.dumps(doc, indent=2) + "\n" if doc else ""
    span = _find_block(body, key)
    if value is None:
        return body if span is None else body[:span[0]] + body[span[1]:]
    block = _block(key, str(value))
    if span is None:
        return (body.rstrip("\n") + "\n\n" if body.strip() else "") + block
    return body[:span[0]] + block + body[span[1]:]


def _exclude(rt, files: list[str]) -> None:
    p = rt.common_dir / "info" / "exclude"
    lines = p.read_text(encoding="utf-8").splitlines() if p.is_file() else []
    keep, i = [], 0
    while i < len(lines):  # drop the block echo wrote last time
        if lines[i] == EXCLUDE_MARK:
            i += 1
            while i < len(lines) and lines[i] != EXCLUDE_MARK + " end":
                i += 1
            i += 1
            continue
        keep.append(lines[i])
        i += 1
    if files:
        keep += [EXCLUDE_MARK, *("/" + f for f in files), EXCLUDE_MARK + " end"]
    stores.write_atomic(p, ("\n".join(keep) + "\n").encode("utf-8"))
