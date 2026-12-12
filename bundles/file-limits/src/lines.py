"""Line limits over a git project (exported): which files, their lines, and one refusal with guidance.

A check runs on one of two views. `staged`: the index, as the commit will hold it (a partly staged file counts as
staged), checking only what the staged change touches. `everything`: every tracked file as it is in the worktree.
"""
import subprocess
from pathlib import Path


class View:
    def __init__(self, root: Path, staged: bool):
        self.root, self.staged = root, staged
        self._cat = None
        self.files = self._git_z("ls-files")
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
    view = View(api.project.root, staged)
    try:
        totals: dict = {}
        touched = set()
        for f in view.files:
            if not f.endswith(suffix):
                continue
            key = group_of(view, f)
            if key is None:
                continue
            totals[key] = totals.get(key, 0) + view.lines(f)
            if view.touched(f):
                touched.add(key)
    finally:
        view.close()
    refuse(api, [describe(k, totals[k]) + f", limit {limit}" for k in sorted(touched) if totals[k] > limit], guidance)


def refuse(api, errors: list[str], guidance: str) -> None:
    if errors:
        raise api.Refuse("\n".join(errors + ["", guidance]))
