"""Line limits over a git project (exported): which files, their lines, and one refusal with guidance.

A check runs on one of two views. `staged`: the index, as the commit will hold it (a partly staged file counts as
staged), checking only what the staged change touches. `everything`: every tracked file as it is in the worktree.

The script validators of the limits (`gates run`) count the same way, over the worktree files the gate is given: the
command behind each reads the gate's input and prints violations (`gate_input`, `violation`, `gate_groups`).
"""
import json
import subprocess
import sys
from contextvars import ContextVar
from pathlib import Path

# (view, groups found over the limit) while a gate measures: check_groups then reports instead of refusing.
_measuring: ContextVar[tuple | None] = ContextVar("echo_file_limits_measuring", default=None)


class View:
    def __init__(self, root: Path, staged: bool, files: list[str] | None = None):
        """`files`: the files to look at in place of the tracked ones."""
        self.root, self.staged = root, staged
        self._cat = None
        self.files = self._git_z("ls-files") if files is None else files
        self.changed = set(self._git_z("diff", "--cached", "--name-only", "--diff-filter=ACMR")) if staged else None

    def _git_z(self, *args: str) -> list[str]:
        r = subprocess.run(["git", "-C", str(self.root), *args, "-z"], capture_output=True, check=True)
        return [f for f in r.stdout.decode("utf-8").split("\0") if f]

    def touched(self, f: str) -> bool:
        """Whether `f` is part of what this view checks (every file when not staged)."""
        return self.changed is None or f in self.changed

    def read(self, f: str) -> bytes | None:
        """The file as the view sees it; None when it is not there (deleted in the worktree)."""
        if not self.staged:
            p = self.root / f
            return p.read_bytes() if p.is_file() else None
        if self._cat is None:
            self._cat = subprocess.Popen(["git", "-C", str(self.root), "cat-file", "--batch"], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE)
        self._cat.stdin.write(f":{f}\n".encode("utf-8"))
        self._cat.stdin.flush()
        header = self._cat.stdout.readline().decode("utf-8").split()
        if len(header) < 3 or header[1] != "blob":
            return None
        data = self._cat.stdout.read(int(header[2]))
        self._cat.stdout.read(1)
        return data

    def lines(self, f: str) -> int:
        data = self.read(f)
        if not data:
            return 0
        return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)

    def close(self) -> None:
        if self._cat is not None:
            self._cat.stdin.close()
            self._cat.wait()
            self._cat = None


def check_groups(api, staged: bool, group_of, suffix: str, describe, limit: int, guidance: str) -> None:
    """Sum the lines of files ending in `suffix` per group (`group_of(view, f)` -> a key or None) and refuse when a
    group the view touches is over `limit`. `describe(key, total)` gives the line of a group."""
    measuring = _measuring.get()
    view = measuring[0] if measuring else View(api.project.root, staged)
    try:
        totals: dict = {}
        members: dict = {}
        touched = set()
        for f in view.files:
            if not f.endswith(suffix):
                continue
            key = group_of(view, f)
            if key is None:
                continue
            totals[key] = totals.get(key, 0) + view.lines(f)
            members.setdefault(key, []).append(f)
            if view.touched(f):
                touched.add(key)
    finally:
        view.close()
    over = [(k, describe(k, totals[k]) + f", limit {limit}", members[k]) for k in sorted(touched) if totals[k] > limit]
    if measuring:
        measuring[1].extend(over)
        return
    refuse(api, [fact for _, fact, _ in over], guidance)


def refuse(api, errors: list[str], guidance: str) -> None:
    if errors:
        raise api.Refuse("\n".join(errors + ["", guidance]))


def gate_input() -> dict:
    """What `script-gates` gives a validator on stdin."""
    return json.loads(sys.stdin.buffer.read())


def violation(path: str, kind: str, fact: str, guidance: str, *, inputs=None) -> None:
    """One violation of a limit, as a script validator prints it: about the whole of `path`, so with no line."""
    record = {"path": path, "kind": kind, "grade": "B", "why": f"{fact}\n\n{guidance}"}
    if inputs:
        record["inputs"] = sorted(inputs)
    print(json.dumps(record))


def gate_groups(api, check, kind: str, guidance: str, manifests) -> None:
    """The validator of a limit on groups of files: what `check` (a handler built on check_groups) counts in the
    gate's files, reported for each group over the limit that a named entry belongs to (a counted file of it, or one of
    the files that make it). `manifests(view)` gives a function of a group's key to those files, the one to report
    first; with none the violation is at the group's first counted file."""
    given = gate_input()
    view = View(api.project.root, False, given["all_files"])
    over: list = []
    token = _measuring.set((view, over))
    try:
        check(api, {})
    finally:
        _measuring.reset(token)
    made_by = manifests(view)
    asked = {e["path"] for e in given["entries"]}
    for key, fact, members in over:
        own = made_by(key)
        inputs = asked.intersection([*own, *members])
        if inputs:
            violation(own[0] if own else min(members), kind, fact, guidance, inputs=inputs)


def echo1_limit(api, payload: dict, script: str) -> dict:
    """core:import of a limit unit: echo 1 set the limit as the argument of its check's trigger line (`git:pre-commit
    <script> LIMIT [--all] [--ext .a,.b]`, file-limits' alone taking --ext); the line the project kept is the unit's
    max_lines (and extensions). Two lines of one check, or an argument echo 1 did not take, refuse."""
    p = Path(payload["v1"]) / "triggers.txt"
    lines = [" ".join(l.split()) for l in p.read_text(encoding="utf-8-sig").splitlines()] if p.is_file() else []
    mine = [l for l in lines if l.split()[1:2] == [script]]
    if not mine:
        return {}
    if len(mine) > 1:
        raise api.EchoError(f"triggers.txt runs {script} {len(mine)} times: one limit per unit in echo 2")
    words, settings, notes = mine[0].split(), {}, []
    if words[0] != "git:pre-commit" or len(words) < 3 or not words[2].isdigit():
        raise api.EchoError(f"triggers.txt: {mine[0]}: not `git:pre-commit {script} LIMIT`")
    settings["max_lines"] = int(words[2])
    rest = words[3:]
    while rest:
        flag = rest.pop(0)
        if flag == "--all":
            notes.append(f"{script} --all: echo 2 checks the whole tree in `check`, a commit only what it changes")
        elif flag == "--ext" and rest and api.unit.name == "file-limits":
            settings["extensions"] = [e.strip().lower() for e in rest.pop(0).split(",") if e.strip()]
        else:
            raise api.EchoError(f"triggers.txt: {mine[0]}: {flag} is not an argument of echo 1's {script}")
    settings = {k: v for k, v in settings.items() if v != api.settings.get(k)}  # the default: nothing to set
    return {"configure": {api.unit.name: settings} if settings else {}, "took": [f"triggers.txt:{mine[0]}"], "notes": notes}
