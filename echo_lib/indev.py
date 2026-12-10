"""Which branches dev lacks, by git alone (docs/design/status.md, "Not in dev").

A branch is in dev when its head is an ancestor of dev, or when its changes are found in dev (a squash merge): the
stable patch id of each file's diff merge-base..branch equals the patch id of the same file in a dev commit since
that merge base. All files found: in dev; some: in dev, N files differ (a conflict resolved at the merge); none:
not in dev. Every local and origin branch is checked, but the ones named in `skip` (dev, staging).

What git said is kept in the git dir (`CACHE`) by commit: a head found in dev, a verdict per branch head and dev
head, the file patch ids of every commit and branch diff. A run asks git only about what is new.
"""
import hashlib
import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .errors import EchoError

CACHE = "echo-status-cache.json"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
DIFF = ("--no-renames", "--full-index", "--no-ext-diff", "--no-textconv")


def _git(root, *args: str, stdin: bytes | None = None) -> bytes:
    r = subprocess.run(["git", "-C", str(root), "-c", "core.quotepath=off", *args], input=stdin,
                       capture_output=True)
    if r.returncode != 0:
        raise EchoError(f"git {args[0]}: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout


def _text(root, *args: str) -> str:
    return _git(root, *args).decode("utf-8", "replace").strip()


def _chunks(diff: bytes) -> list[tuple[str, bytes]]:
    """(path, diff) of each file in a `diff-tree -p` output."""
    out = []
    for part in re.split(rb"^(?=diff --git )", diff, flags=re.M):
        if part.startswith(b"diff --git "):
            # "a/P b/P", P twice (no renames); a quoted path is cut the same way on both sides, so it still matches
            names = part.split(b"\n", 1)[0][len(b"diff --git a/"):]
            out.append((names[:(len(names) - 3) // 2].decode("utf-8", "replace"), part))
    return out


def _commit_chunks(diff: bytes) -> dict[str, list[tuple[str, bytes]]]:
    """{commit: its file diffs} of a `diff-tree --stdin -p` output (each commit's diff follows its id line)."""
    out, sha = {}, None
    for part in re.split(rb"^([0-9a-f]{40}|[0-9a-f]{64})\n", diff, flags=re.M):
        if re.fullmatch(rb"[0-9a-f]{40}|[0-9a-f]{64}", part):
            sha = part.decode()
            out.setdefault(sha, [])
        elif sha:
            out[sha] += _chunks(part)
    return out


def _patch_ids(root, chunks: list[bytes], width: int) -> list[str]:
    """The stable patch id of each file diff, all in one `git patch-id`; a diff it gives none (binary, a mode
    change) is known by its index line, or by its whole text."""
    if not chunks:
        return []
    feed = b"".join(f"commit {n:0{width}x}\n".encode() + c + (b"" if c.endswith(b"\n") else b"\n")
                    for n, c in enumerate(chunks))
    ids = {}
    for line in _git(root, "patch-id", "--stable", stdin=feed).decode().splitlines():
        pid, _, n = line.partition(" ")
        ids[int(n, 16)] = pid
    out = []
    for n, c in enumerate(chunks):
        index = re.search(rb"^index (\S+)", c, re.M)
        out.append(ids.get(n) or (f"index {index.group(1).decode()}" if index
                                  else f"text {hashlib.sha1(c).hexdigest()}"))
    return out


def _cache_path(root) -> Path:
    return Path(_text(root, "rev-parse", "--path-format=absolute", "--git-common-dir")) / CACHE


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {k: data[k] for k in ("in", "seen", "commits", "branches") if isinstance(data.get(k), (list, dict))}
    except (OSError, ValueError, AttributeError):
        return {}


def _save(path: Path, cache: dict) -> None:
    """Best effort: a cache that is not written is asked again next run."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(cache, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)


def _refs(root, skip: set[str]) -> list[dict]:
    """Every local and origin branch but `skip`, one entry per head: a local branch and origin's at the same head
    are one, under the local name."""
    fmt = "%(refname)%00%(objectname)%00%(objectname:short)%00%(committerdate:iso-strict)"
    local, remote = {}, {}
    for line in _text(root, "for-each-ref", f"--format={fmt}", "refs/heads", "refs/remotes/origin").splitlines():
        ref, sha, short, when = line.split("\0")
        if ref.startswith("refs/heads/"):
            local[ref[len("refs/heads/"):]] = (sha, short, when)
        elif ref != "refs/remotes/origin/HEAD":
            remote[ref[len("refs/remotes/origin/"):]] = (sha, short, when)
    out = [{"branch": n, "ref": n, "sha": v[0], "head": v[1], "since": v[2]} for n, v in local.items()]
    out += [{"branch": f"origin/{n}", "ref": f"origin/{n}", "sha": v[0], "head": v[1], "since": v[2]}
            for n, v in remote.items() if local.get(n, (None,))[0] != v[0]]
    return [b for b in out if b["branch"].removeprefix("origin/") not in skip]


def check(root, dev_ref: str, skip: set[str]) -> tuple[list[dict], int]:
    """(the branches dev lacks in full, newest first: {branch, ref, head, since, found, files, state}; how many
    branches were checked)."""
    refs = _refs(root, skip)
    dev = _text(root, "rev-parse", "--verify", f"{dev_ref}^{{commit}}")
    merged = set(_text(root, "for-each-ref", f"--merged={dev}", "--format=%(objectname)", "refs/heads",
                       "refs/remotes/origin").split())
    path = _cache_path(root)
    cache = {"in": [], "seen": {}, "commits": {}, "branches": {}, **_load(path)}
    known_in = set(cache["in"])
    seen = {k: v for k, v in cache["seen"].items() if k.endswith(f" {dev}")}
    todo = sorted({b["sha"] for b in refs if b["sha"] not in merged and b["sha"] not in known_in
                   and f"{b['sha']} {dev}" not in seen})

    def ranges(head: str) -> tuple[str, str, list[str]]:
        """(head, merge base, dev's commits since it); unrelated histories: the empty tree, all of dev."""
        r = subprocess.run(["git", "-C", str(root), "merge-base", head, dev], capture_output=True, text=True)
        base = r.stdout.strip() if r.returncode == 0 else ""
        span = f"{base}..{dev}" if base else dev
        return head, base or EMPTY_TREE, _text(root, "rev-list", "--no-merges", span).split()

    with ThreadPoolExecutor(max_workers=8) as pool:
        spans = list(pool.map(ranges, todo))
        new_commits = sorted({c for _, _, cs in spans for c in cs if c not in cache["commits"]})
        new_heads = [(h, b) for h, b, _ in spans if f"{b} {h}" not in cache["branches"]]
        diffs = pool.map(lambda hb: _chunks(_git(root, "diff-tree", "-p", *DIFF, hb[1], hb[0])), new_heads)
        commit_diffs = (_commit_chunks(_git(root, "diff-tree", "-p", "--root", *DIFF, "--stdin",
                                            stdin="".join(f"{c}\n" for c in new_commits).encode()))
                        if new_commits else {})
        diffs = list(diffs)
    pending = [(("branch", f"{b} {h}"), d) for (h, b), d in zip(new_heads, diffs)]
    pending += [(("commit", c), commit_diffs.get(c, [])) for c in new_commits]
    ids = iter(_patch_ids(root, [c for _, d in pending for _, c in d], len(dev)))
    for (kind, key), d in pending:
        cache["branches" if kind == "branch" else "commits"][key] = [[p, next(ids)] for p, _ in d]

    for head, base, commits in spans:
        files = cache["branches"][f"{base} {head}"]
        found_in_dev = {(p, i) for c in commits for p, i in cache["commits"][c]}
        found = sum(1 for p, i in files if (p, i) in found_in_dev)
        seen[f"{head} {dev}"] = [found, len(files)]
        if found == len(files):
            known_in.add(head)
    heads = {b["sha"] for b in refs}
    _save(path, {"in": sorted(known_in & heads), "seen": seen, "commits": cache["commits"],
                 "branches": {k: v for k, v in cache["branches"].items() if k.split()[-1] in heads}})
    out = []
    for b in refs:
        if b["sha"] in merged or b["sha"] in known_in:
            continue
        found, files = seen[f"{b['sha']} {dev}"]
        state = f"in dev, {files - found} file(s) differ" if found else "not in dev"
        out.append({**{k: b[k] for k in ("branch", "ref", "head", "since")}, "found": found, "files": files,
                    "state": state})
    return sorted(out, key=lambda b: b["since"], reverse=True), len(refs)

