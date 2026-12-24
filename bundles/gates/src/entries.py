"""What a run was asked to check: arguments, lists and git turned into entries, `{"path", "ranges"}`.

A path is one of the project's files as git spells it, from the root, with `/`. What was asked and cannot be checked
is never dropped: it comes back as a reason beside the entries.
"""
import codecs
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

from . import report

LINES = re.compile(r"(?P<path>.+):(?P<ranges>[0-9]{1,9}-[0-9]{1,9}(?:,[0-9]{1,9}-[0-9]{1,9})*)", re.S)


class GitFailed(Exception):
    pass


def miss(why: str, path: str | None = None) -> dict:
    return {"path": path, "why": why}


# git ---------------------------------------------------------------------------------------------------------------

def _git(root: Path, *args: str) -> str:
    """git's output; its file names are bytes, one that is not UTF-8 keeps them as surrogates."""
    try:
        r = subprocess.run(["git", "-C", str(root), *args], stdin=subprocess.DEVNULL, capture_output=True)
    except OSError as e:
        raise GitFailed(f"git {args[0]}: {e}") from None
    if r.returncode != 0:
        said = r.stderr.decode("utf-8", "replace").strip() or f"exit code {r.returncode}"
        if args[0] == "merge-base" and r.returncode == 1:  # git's answer, not its failure, and it says nothing
            said = "they share no commit (a shallow clone does not hold it)"
        raise GitFailed(f"git {' '.join(args)}: {said}")
    return r.stdout.decode("utf-8", "surrogateescape")


def _names(root: Path, *args: str) -> list[str]:
    """A git file list, always read with -z: without it git quotes spaces and Cyrillic."""
    return [n for n in _git(root, args[0], "-z", *args[1:]).split("\0") if n]


def project_files(root: Path) -> list[str]:
    """Tracked files and new ones git does not ignore, as they lie in the worktree: a deleted file is out, a
    submodule and a nested repository are folders, not files."""
    names = set(_names(root, "ls-files", "--cached", "--others", "--exclude-standard"))
    return sorted(n for n in report.inputs(root, names) if os.path.isfile(root / n))


def changed_files(root: Path, base: str) -> set[str]:
    """Files that differ from the commit HEAD and `base` last shared: committed since, uncommitted and new. Gates
    read the worktree, so the worktree is what is compared."""
    if base.startswith("-"):
        raise GitFailed("not the name of a commit")
    shared = _git(root, "merge-base", base, "HEAD").strip()
    return {*_names(root, "diff", "--name-only", "--no-renames", "--diff-filter=d", shared, "--"),
            *_names(root, "ls-files", "--others", "--exclude-standard")}


# names -------------------------------------------------------------------------------------------------------------

def _under(root: str, path: str) -> str | None:
    """`path` from `root`, with `/`; None when it is outside."""
    r, p = os.path.normcase(root).rstrip(os.sep), os.path.normcase(path)
    if p.rstrip(os.sep) == r:
        return "."
    return path[len(r) + 1:].replace(os.sep, "/") if p.startswith(r + os.sep) else None


class Tree:
    """The project's files and folders, found by the name a person or a script gives."""

    def __init__(self, root: Path, files: list[str], cwd: Path):
        self.root, self.cwd = os.path.realpath(root), os.path.realpath(cwd)
        self.files, self.folders = set(files), {"."}
        for f in files:
            while "/" in f:
                f = f.rpartition("/")[0]
                if f in self.folders:
                    break
                self.folders.add(f)
        self._folded: dict[str, list[str]] | None = None

    def relative(self, text: str) -> str | None:
        raw = os.path.join(self.cwd, text)
        if os.name == "posix":
            # The kernel must walk every component before we collapse dots. A symlink
            # followed by .. refers to the target's parent. Keep a file link's own git name.
            if stat.S_ISDIR(os.stat(raw).st_mode):
                return _under(self.root, os.path.realpath(raw))
            parent, leaf = os.path.split(raw)
            return _under(self.root, os.path.join(os.path.realpath(parent), leaf))
        full = os.path.normpath(raw)
        rel = _under(self.root, full)
        if rel is None:  # the same place by another name: a link, a mapped drive, a short Windows name
            rel = _under(self.root, os.path.join(os.path.realpath(os.path.dirname(full)), os.path.basename(full)))
        return rel

    def find(self, text: str) -> str | None:
        """The project's file or folder `text` names, as git spells it (`assets/foo.cs` finds `Assets/Foo.cs` where
        the file system says they are one)."""
        if "\0" in text:
            return None
        try:
            rel = self.relative(text)
        except OSError:
            return None
        if rel is None:
            return None
        if rel in self.files or rel in self.folders:
            return rel
        if self._folded is None:
            self._folded = {}
            for name in self.files | self.folders:
                self._folded.setdefault(name.casefold(), []).append(name)
        return next((n for n in self._folded.get(rel.casefold(), ()) if self._same(n, rel)), None)

    def _same(self, a: str, b: str) -> bool:
        try:
            return os.path.samefile(os.path.join(self.root, a), os.path.join(self.root, b))
        except OSError:
            return False

    def why_not(self, text: str) -> str:
        """Why `text` is none of the project's files and folders."""
        if "\0" in text:
            return "not a path: it holds a NUL character"
        try:
            rel = self.relative(text)
        except OSError as e:
            return f"cannot resolve path: {e.strerror}"
        if rel is None:
            return "outside the project"
        full = os.path.join(self.root, rel)
        if os.path.isdir(full):
            return "matches nothing: no file of the project is in this folder"
        if os.path.lexists(full):
            return "matches nothing: git ignores this file or cannot follow it, it is not one of the project's"
        return "no such file or folder (lines are given as PATH:FROM-TO)"

    def inside(self, folder: str) -> list[str]:
        return [f for f in self.files if folder == "." or f.startswith(folder + "/")]


# asked -------------------------------------------------------------------------------------------------------------

def _listed(name: str, cwd: Path) -> list[str]:
    """The entries of a list file, one a line; `-`: stdin. Windows PowerShell writes UTF-16 with a BOM."""
    if name == "-":
        data = sys.stdin.buffer.read()
    else:
        with open(os.path.join(cwd, name), "rb") as f:
            data = f.read()
    utf16 = data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    text = data.decode("utf-16", "replace") if utf16 else data.decode("utf-8-sig", "surrogateescape")
    return [line for raw in text.split("\n") if (line := raw.removesuffix("\r")).strip()]


def _count(path: str) -> int:
    with open(path, "rb") as f:
        data = f.read()
    return data.count(b"\n") + (0 if not data or data.endswith(b"\n") else 1)


class Selection:
    """The files chosen so far with their lines, and what of the asked could not be."""

    def __init__(self, tree: Tree):
        self.tree = tree
        self.chosen: dict[str, list | None] = {}  # None: the whole file
        self.missed: list[dict] = []

    def whole(self, names) -> None:
        self.chosen.update(dict.fromkeys(names))

    def add(self, text: str) -> None:
        """One entry. A name that is a file of the project as it stands is that file, whatever colons it has."""
        if not text:
            self.missed.append(miss("empty path (use . for the current folder)", text))
            return
        name, ranges = text, None
        found = self.tree.find(name)
        if found is None and (m := LINES.fullmatch(text)):
            name = m["path"]
            ranges = [tuple(map(int, r.split("-"))) for r in m["ranges"].split(",")]
            found = self.tree.find(name)
        if found is None:
            self.missed.append(miss(self.tree.why_not(name), text))
        elif found in self.tree.files and name[-1] in (os.sep, os.altsep):
            self.missed.append(miss("a trailing separator requires a folder", text))
        elif ranges is not None:
            self._lines(text, found, ranges)
        elif found in self.tree.files:
            self.whole([found])
        elif names := self.tree.inside(found):
            self.whole(names)
        else:
            self.missed.append(miss("matches nothing: the project has no files", text))

    def _lines(self, text: str, name: str, ranges: list[tuple[int, int]]) -> None:
        if name not in self.tree.files:
            self.missed.append(miss("a folder has no lines", text))
            return
        try:
            total = _count(os.path.join(self.tree.root, name))
        except OSError as e:
            self.missed.append(miss(f"cannot be read: {e.strerror}", text))
            return
        for first, last in ranges:
            if not 1 <= first <= last:
                self.missed.append(miss(f"{first}-{last} is no range of lines: they count from 1, FROM up to TO", text))
            elif first > total:
                self.missed.append(miss(f"{first}-{last} matches nothing: the file has {total} lines", text))
            elif self.chosen.get(name, []) is not None:
                self.chosen.setdefault(name, []).append([first, min(last, total)])

    def entries(self) -> list[dict]:
        out = []
        for name, ranges in sorted(self.chosen.items()):
            if _utf8(name):
                out.append({"path": name, "ranges": None if ranges is None else _joined(ranges)})
            else:
                self.missed.append(miss("its name is not UTF-8, no gate can be given it", name))
        return out


def _utf8(name: str) -> bool:
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _joined(ranges: list) -> list:
    """Ranges in order, the overlapping and adjacent ones made one."""
    out: list = []
    for first, last in sorted(ranges):
        if out and first <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], last)
        else:
            out.append([first, last])
    return out


def select(root: Path, cwd: Path, paths=(), lists=(), everything: bool = False,
           changed_from: str | None = None) -> tuple[list[dict], list[str], list[dict]]:
    """(entries, every file of the project, what could not be taken: `{"path", "why"}`). Relative names, of the lists
    too, are from `cwd`."""
    missed, asked = [], list(map(os.fsdecode, paths))
    for name in map(os.fsdecode, lists):
        try:
            asked += _listed(name, cwd)
        except (OSError, ValueError, AttributeError) as e:  # AttributeError: this process has no stdin
            missed.append(miss(f"the list cannot be read: {e}", name))
    try:
        files = project_files(root)
    except GitFailed as e:
        return [], [], [*missed, miss(str(e))]
    found = Selection(Tree(root, files, cwd))
    for text in asked:
        found.add(text)
    if everything:
        found.whole(files)
    if changed_from is not None:
        try:
            found.whole(changed_files(root, changed_from).intersection(files))
        except GitFailed as e:
            missed.append(miss(f"what changed from {changed_from!r} is unknown: {e}"))
    entries = found.entries()
    return entries, [f for f in files if _utf8(f)], missed + found.missed
