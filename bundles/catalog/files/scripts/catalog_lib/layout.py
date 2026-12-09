"""`layout`: moves the old shared files of `_echo/` into files of their own, and resolves the merge conflicts the
old files give.

Every file a branch writes in `_echo/` is now its own: an area or tag (`areas/NAME.json`), a section of knowledge
(`knowledge/AREA/TAG.md`), its search keys (`search/AREA/TAG.json`), a skill binding (`bindings/`), a journal event
(`history/`), a branch's usage log (`hits/BRANCH.jsonl`); the index is printed, not kept. Branches that change
different things never touch one file, so git merges them as they are (GitHub too: no merge driver needed).

The old files (`areas.txt`, `tags.txt`, `skills.txt`, `history.jsonl`, `hits.jsonl`, `index.md`, `search/keys.json`,
the area's file of every section `knowledge/AREA.md`) are still read; `layout` moves them. A branch made before the
move keeps writing them: merging main into it stops on them (main deleted what the branch changed). `layout` then
takes each side's changes against the merge base and writes them into the new files; only a section both sides
changed differently is left with conflict markers.
"""
import json
import subprocess
from pathlib import Path

from echo_lib.history import write_event
from echo_lib.project import Dictionary, save_skill_lines, skill_lines, write_text

from . import search, stats
from .knowledge import KnowledgeFile, Section, legacy_path, parse_md, parse_text, render_md, section_path

DICTIONARIES = ("areas.txt", "tags.txt")
FILES = (*DICTIONARIES, "skills.txt", "history.jsonl", "hits.jsonl", "index.md", "search/keys.json")
NEW = ("areas", "tags", "bindings", "history", "hits", "search", "knowledge")
REMOVED = object()


def _git(project, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", "-C", str(project.root), *args], capture_output=True)
    if check and r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "replace").strip())
    return r


def _is_git(project) -> bool:
    try:
        return _git(project, "rev-parse", "--git-dir", check=False).returncode == 0
    except FileNotFoundError:
        return False


def _merging(project) -> tuple[str, str, str] | None:
    """(base, ours, theirs) commits of the merge in progress, or None."""
    if not _is_git(project) or _git(project, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode:
        return None
    revs = [_git(project, "rev-parse", r).stdout.decode().strip() for r in ("HEAD", "MERGE_HEAD")]
    base = _git(project, "merge-base", *revs, check=False).stdout.decode().split()
    return (base[0] if base else ""), revs[0], revs[1]


def _tree(project, rev: str) -> set[str]:
    """Files of `_echo/` at a commit, relative to `_echo/`."""
    if not rev:
        return set()
    out = _git(project, "ls-tree", "-r", "-z", "--name-only", rev, "--", "_echo/").stdout.decode("utf-8")
    return {p[len("_echo/"):] for p in out.split("\0") if p}


def _show(project, rev: str, rel: str) -> str:
    return _git(project, "show", f"{rev}:_echo/{rel}").stdout.decode("utf-8-sig")


def _unmerged(project) -> set[str]:
    out = _git(project, "diff", "--name-only", "-z", "--diff-filter=U", "--", "_echo/").stdout.decode("utf-8")
    return {p for p in out.split("\0") if p}


def _old_files_at(project, rev: str, tree: set[str]) -> set[str]:
    return {rel for rel in tree if rel in FILES
            or Path(rel).parent.as_posix() == "knowledge" and _is_legacy_knowledge(project, rel, _show(project, rev, rel))}


def _owned(project) -> set[str]:
    from echo_lib.bundles import load_record
    return {k[len("file:"):] for r in load_record(project).values() for k in r.get("items", {}) if k.startswith("file:")}


def _is_legacy_knowledge(project, rel: str, text: str | None = None) -> bool:
    """`knowledge/AREA.md` (or `_all.md` for `*`) of the project: where `set` used to write an area's sections."""
    p = Path(rel)
    if p.parent.as_posix() != "knowledge" or p.suffix != ".md" or rel in _owned(project):
        return False
    if text is None:
        f = project.echo_dir / rel
        if not f.is_file():
            return False
        text = f.read_text(encoding="utf-8-sig")
    area = parse_text(text, Path(rel)).area
    return legacy_path(project, area) == project.echo_dir / rel


def legacy_files(project) -> list[str]:
    """The old shared files left in the working tree, relative to `_echo/`."""
    found = [rel for rel in FILES if (project.echo_dir / rel).exists()]
    if project.knowledge_dir.is_dir():
        found += [f"knowledge/{p.name}" for p in sorted(project.knowledge_dir.glob("*.md"))
                  if _is_legacy_knowledge(project, f"knowledge/{p.name}")]
    return found


def problems(project) -> list[str]:
    old = legacy_files(project)
    return [f"_echo/ still has old shared files ({', '.join(old)}): run `python _echo/echo.py layout`"] if old else []


# --- each kind: the changes of one side against the base, written into the new files ----------------------------

def _dictionary(text: str) -> dict[str, object]:
    out: dict[str, object] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("!"):
            out[line[1:].split()[0]] = REMOVED
        else:
            name, *desc = line.split(None, 1)
            out[name] = desc[0].strip() if desc else ""
    return out


def _apply_dictionary(project, rel: str, base: str, side: str) -> None:
    directory = project.areas_dir if rel == "areas.txt" else project.tags_dir
    d = Dictionary(directory)
    old, new = _dictionary(base), _dictionary(side)
    for name in old.keys() | new.keys():
        if name in old and name not in new:
            continue  # a line the side dropped: the old file never lost a name, only marked it removed
        if new[name] == old.get(name):
            continue
        if new[name] is REMOVED:
            d.mark_removed(name)
        else:
            d.add(name, new[name])
    d.save()


def _lines(text: str) -> list[str]:
    return [" ".join(l.split()) for l in text.splitlines() if l.strip() and not l.strip().startswith("#")]


def _apply_skills(project, base: str, side: str) -> None:
    lines = skill_lines(project)
    old, new = set(_lines(base)), set(_lines(side))
    save_skill_lines(project, [l for l in lines if not (l in old and l not in new)] + sorted(new - old))


def _apply_history(project, base: str, side: str) -> None:
    for n, line in enumerate(side.splitlines(), 1):
        if line.strip():  # `line`: the old journal's order of the events of one second
            write_event(project, {**json.loads(line), "line": n})  # named by the event: nothing is doubled


def _apply_hits(project, base: str, side: str) -> None:
    have = set(stats.hit_lines(project))
    add = [l for l in side.splitlines() if l.strip() and l not in have]
    if add:
        p = stats.hits_file(project)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8", newline="\n") as f:
            f.write("".join(l + "\n" for l in add))


def _apply_keys(project, base: str, side: str) -> None:
    keys = search.load_keys(project)
    for sid, v in (json.loads(side) if side.strip() else {}).items():
        keys.setdefault(sid, v)  # a section whose text changed since gets new keys: its hash no longer matches
    search.save_all(project, keys)


def _sections(text: str, rel: str) -> tuple[str, dict[str | None, str]]:
    kf = parse_text(text, Path(rel))
    out: dict[str | None, str] = {None: kf.common} if kf.common else {}
    out.update({s.tag: s.text for s in kf.sections})
    return kf.area, out


def _apply_knowledge(project, rel: str, base: str, side: str, conflicts: list[str]) -> None:
    area, new = _sections(side, rel)
    _, old = _sections(base, rel) if base.strip() else (area, {})
    for tag in old.keys() | new.keys():
        want, was = new.get(tag), old.get(tag)
        if want == was:
            continue
        path = section_path(project, area, tag)
        cur = _section_text(path, tag)
        if cur in (None, was, want):
            _write_section(project, path, area, tag, want)
        else:
            conflicts.append(path.relative_to(project.root).as_posix())
            marked = f"<<<<<<< current\n{cur}\n=======\n{want or ''}\n>>>>>>> {rel}"
            _write_section(project, path, area, tag, marked)


def _section_text(path: Path, tag: str | None) -> str | None:
    if not path.exists():
        return None
    kf = parse_md(path)
    return kf.common if tag is None else next((s.text for s in kf.sections if s.tag == tag), None)


def _write_section(project, path: Path, area: str, tag: str | None, text: str | None) -> None:
    if not text:
        path.unlink(missing_ok=True)
        if path.parent.is_dir() and not any(path.parent.iterdir()):
            path.parent.rmdir()
        return
    kf = KnowledgeFile(path=path, area=area, common=text if tag is None else "")
    if tag is not None:
        kf.sections = [Section(tag, 0, text)]
    write_text(path, render_md(kf))


# --- the command ---------------------------------------------------------------------------------------------------

def _apply(project, rel: str, base: str, side: str, conflicts: list[str]) -> None:
    if rel in DICTIONARIES:
        _apply_dictionary(project, rel, base, side)
    elif rel == "skills.txt":
        _apply_skills(project, base, side)
    elif rel == "history.jsonl":
        _apply_history(project, base, side)
    elif rel == "hits.jsonl":
        _apply_hits(project, base, side)
    elif rel == "search/keys.json":
        _apply_keys(project, base, side)
    elif rel.startswith("knowledge/"):
        _apply_knowledge(project, rel, base, side, conflicts)
    # index.md: printed now, nothing to keep


def _merge(project, merge: tuple[str, str, str], conflicts: list[str], restored: set[str]) -> list[str]:
    """A merge in progress: each side's old files against the merge base, read from the commits (git may have
    taken an old file for a new one renamed and merged the two)."""
    base, ours, theirs = merge
    trees = {r: _tree(project, r) for r in merge}
    old = {r: _old_files_at(project, r, trees[r]) for r in merge}
    for rev, other in ((ours, theirs), (theirs, ours)):  # a new file one side added is that side's as it is
        for rel in trees[rev] - trees[other] - trees[base] - old[rev]:
            if rel.split("/")[0] in NEW:
                f = project.echo_dir / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(_git(project, "show", f"{rev}:_echo/{rel}").stdout)
                restored.add(f"_echo/{rel}")
    done = []
    for rel in sorted(old[base] | old[ours] | old[theirs]):
        was = _show(project, base, rel) if rel in trees[base] else ""
        sides = [_show(project, r, rel) for r in (ours, theirs) if rel in old[r]]
        (project.echo_dir / rel).unlink(missing_ok=True)
        if len(sides) == 2:  # neither side moved the file: nothing holds the base yet
            _apply(project, rel, "", was, conflicts)
        for side in sides:
            if side != was:
                _apply(project, rel, was, side, conflicts)
        done.append(rel)
    return done


def _stage(project, done: list[str], conflicts: list[str]) -> None:
    _git(project, "rm", "-q", "--cached", "--ignore-unmatch", "--", *[f"_echo/{r}" for r in done])
    dirs = [f"_echo/{d}" for d in NEW if (project.echo_dir / d).exists()
            or _git(project, "ls-files", "--", f"_echo/{d}").stdout.strip()]
    if dirs:
        _git(project, "add", "-A", "--", *dirs, *[f":(exclude){c}" for c in conflicts])


def run(project) -> tuple[list[str], list[str]]:
    """Moves every old file into the new ones (in a merge: each side's changes); stages the result. Returns (the
    old files moved, the files left with conflict markers)."""
    conflicts: list[str] = []
    merge, restored = _merging(project), set()
    done = _merge(project, merge, conflicts, restored) if merge else []
    for rel in legacy_files(project):
        f = project.echo_dir / rel
        text = f.read_text(encoding="utf-8-sig")
        f.unlink()  # read as the old file no more: what it holds goes in once (git keeps it until the commit)
        _apply(project, rel, "", text, conflicts)
        done.append(rel)
    if merge:  # both sides changed one new file: git's own conflict, left to the user
        conflicts += sorted(p for p in _unmerged(project)
                            if p[len("_echo/"):] not in done and p not in restored and p not in conflicts)
    if done and _is_git(project):
        _stage(project, done, conflicts)
    return done, conflicts
