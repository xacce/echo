"""Read dev by object id. Carry line ages and consecutive repair counts across first-parent diffs."""
import hashlib
import subprocess
from contextlib import contextmanager
from difflib import SequenceMatcher
from itertools import groupby

from echo.api import EchoError
from echo_ext.matt_flow import flow
from echo_ext.pr import branches


def git(root, *args):
    run = subprocess.run(["git", *args], cwd=root, capture_output=True)
    if run.returncode:
        raise EchoError(run.stderr.decode("utf-8", "replace"))
    return run.stdout


def dev_head(api):
    ref = flow.chain_base(api.project.root, branches.role(api, "dev"))
    return api.git("rev-parse", "--verify", ref + "^{commit}")


def tree(root, head):
    paths = {}
    for entry in git(root, "ls-tree", "-rz", head).split(b"\0"):
        if entry.startswith(b"100"):
            info, path = entry.split(b"\t", 1)
            try:
                name = path.decode()
            except UnicodeDecodeError:
                continue
            if ":" not in name and "\\" not in name:
                paths[name] = info.split()[-1].decode()
    return paths


@contextmanager
def reader(root):
    """One cat-file process even for a project with thousands of files."""
    with subprocess.Popen(["git", "cat-file", "--batch"], cwd=root, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as proc:
        def read(oid):
            proc.stdin.write(oid.encode() + b"\n")
            proc.stdin.flush()
            header = proc.stdout.readline().split()
            if len(header) != 3 or header[1] != b"blob":
                raise EchoError(f"cannot read blob {oid}")
            size = int(header[2])
            data = proc.stdout.read(min(size, 8192))
            remaining = size - len(data)
            if b"\0" in data:
                while remaining:
                    chunk = proc.stdout.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        raise EchoError(f"incomplete blob {oid}")
                    remaining -= len(chunk)
            else:
                data += proc.stdout.read(remaining)
            if proc.stdout.read(1) != b"\n":
                raise EchoError(f"incomplete blob {oid}")
            if not data or b"\0" in data:
                return []
            return data.replace(b"\r\n", b"\n").removesuffix(b"\n").split(b"\n")
        try:
            yield read
        finally:
            proc.stdin.close()


def origins(state, path, oid, length):
    """Runs of consecutive lines from the same original file revision."""
    source = oid + ":" + path
    runs = state.get("origins", {}).get(source, [(length, source, 0)])
    for count, birth, start in runs:
        for index in range(start, start + count):
            yield birth, index


def keys(state, path, oid, lines):
    for (birth, index), line in zip(origins(state, path, oid, len(lines)), lines, strict=True):
        prefix = f"{birth}\0{index}\0".encode("utf-8", "surrogateescape")
        yield hashlib.sha256(prefix + line).hexdigest()


def inherit(state, path, old, target, new, length, edits):
    # Keep prior revisions too. An exact revert restores even deleted occurrences.
    snapshots = state.setdefault("origins", {})
    original = old + ":" + path
    snapshots.setdefault(original, [[length, original, 0]])
    source = new + ":" + target
    if source in snapshots:
        return
    previous = list(origins(state, path, old, length))
    runs = []
    for op, i, j, a, b in edits:
        for n in range(a, b):
            # Aligned replacements retain their location but get a different content key.
            birth, index = previous[i + n - a] if n - a < j - i else (source, n)
            if runs and runs[-1][1] == birth and runs[-1][2] + runs[-1][0] == index:
                runs[-1][0] += 1
            else:
                runs.append([1, birth, index])
    snapshots[source] = runs


def changes(root, head, previous):
    # Bootstrap from a recent window. Earlier lines form the initial cold backlog.
    args = [previous + ".." + head] if previous else ["-64", head]
    raw = git(root, "log", "--first-parent", "--diff-merges=first-parent", "--reverse", "--format=%H %P",
              "--raw", "--no-abbrev", "--find-renames", "-z", *args, "--")
    fields = iter(raw.split(b"\0"))
    for field in fields:
        if not field.strip():
            continue
        if not field.lstrip().startswith(b":"):
            commit, *parents = field.decode().split()
            continue
        mode, new_mode, old, new, action = field.split()
        path = next(fields).decode("utf-8", "surrogateescape")
        target = next(fields).decode("utf-8", "surrogateescape") if action.startswith(b"R") else path
        if parents:
            yield (commit, path, target, old.decode() if mode.startswith(b":100") else None,
                   new.decode() if new_mode.startswith(b"100") else None)


def expand(runs, length):
    if not runs:
        return [(0, 0)] * length
    return [(date, fixes) for count, date, fixes in runs for _ in range(count)]


def ancestor(root, earlier, later):
    return subprocess.run(["git", "merge-base", "--is-ancestor", earlier, later],
                          cwd=root, capture_output=True).returncode == 0


def repair(root, state, commit):
    if commit in state["repairs"]:
        return
    state["repairs"].append(commit)
    # dev can already include the merge when land has not yet written its evidence.
    # Replay from before the first repair in that case, preserving content coverage.
    if ancestor(root, commit, state["head"]):
        state.pop("ages", None)
        first = next(c for c in state["repairs"] if ancestor(root, c, state["head"]))
        state["head"] = git(root, "rev-parse", first + "^1").decode().strip()


def update(root, head, state, read):
    previous = state.get("head")
    if previous == head:
        return
    if previous and not ancestor(root, previous, head):
        previous = None
        state.pop("ages", None)
    ages = state.setdefault("ages", {})
    clock = state.get("clock", 0)
    for commit, edits in groupby(changes(root, head, previous), lambda e: e[0]):
        clock += 1
        own = commit in state["repairs"]
        edits = list(edits)
        before = {path: ages.pop(path, []) for _, path, *_ in edits}
        for _, path, target, old, new in edits:
            snapshots = state.setdefault("origins", {})
            if old and (not new or path != target) and old + ":" + path not in snapshots:
                snapshots[old + ":" + path] = [[len(read(old)), old + ":" + path, 0]]
            if not new:
                continue
            if old == new:
                ages[target] = before[path]
                if path != target:
                    snapshots.setdefault(new + ":" + target, snapshots[old + ":" + path])
                continue
            after = read(new)
            if not after:
                continue
            if not old:
                source = new + ":" + target
                snapshots.setdefault(source, [[len(after), source, 0]])
                ages[target] = [[len(after), clock, int(own)]]
                continue
            original = read(old)
            prior = expand(before[path], len(original))
            current = []
            diff = SequenceMatcher(None, original, after, autojunk=False).get_opcodes()
            inherit(state, path, old, target, new, len(original), diff)
            for op, i, j, a, b in diff:
                if op == "equal":
                    current.extend(prior[i:j])
                else:
                    for offset in range(b - a):
                        previous_fixes = prior[i + offset][1] if i + offset < j else 0
                        current.append((clock, previous_fixes + 1 if own else 0))
            ages[target] = [[len(list(group)), *value] for value, group in groupby(current)]
    state.update(head=head, clock=clock)
