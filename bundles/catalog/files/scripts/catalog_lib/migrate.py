"""Migrations: checks of the project state that echo requires. Each one reports problems for the agent to fix."""
import fnmatch
import subprocess
from pathlib import PurePosixPath

from echo_lib import changes as dictionary, local, versions
from echo_lib.errors import EchoError

from . import index, layout, limits, skills


def _ignored(project) -> list[str]:
    p = project.migrate_ignore_path
    if not p.exists():
        return []
    lines = (l.strip() for l in p.read_text(encoding="utf-8-sig").splitlines())
    return [l for l in lines if l and not l.startswith("#")]


def nested_agent_files(project) -> list[str]:
    """CLAUDE.md / AGENTS.md below the root. Tracked and untracked files, gitignored ones skipped;
    git does not list files inside submodules or nested repositories, so those are skipped too.
    In private mode they are the team's files: none is reported."""
    if project.private:
        return []
    r = subprocess.run(["git", "-C", str(project.root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                       capture_output=True)
    if r.returncode != 0:
        raise EchoError(f"git ls-files: {r.stderr.decode('utf-8', 'replace').strip()}")
    patterns = _ignored(project)
    found = set()
    for f in r.stdout.decode("utf-8").split("\0"):
        p = PurePosixPath(f)
        if p.name not in local.AGENT_FILES or len(p.parts) < 2 or not (project.root / f).is_file():
            continue
        if any(fnmatch.fnmatch(f, pat) for pat in patterns):
            continue
        found.add(f)
    return sorted(found)


def catalog_problems(project) -> list[str]:
    """The catalog check: links, the layout of `_echo/`, skills, no nested agent files."""
    errs = index.problems(project) + layout.problems(project) + skills.validate(project)
    nested = nested_agent_files(project)
    if nested:
        errs.append(f"nested {'/'.join(local.AGENT_FILES)} ({len(nested)}): {', '.join(nested)}; "
                    "run `python _echo/echo.py migrate`")
    return errs


def report(project) -> list[str]:
    """Everything to do, with instructions. Empty = nothing to migrate."""
    out = [f"- {e}" for e in dictionary.problems(project) + versions.problems(project) + index.problems(project)
           + layout.problems(project)
           + skills.validate(project) + dictionary.orphans(project)]
    nested = nested_agent_files(project)
    if nested:
        out.append(f"- Nested {' / '.join(local.AGENT_FILES)} must move into echo knowledge, then be deleted entirely:")
        out += [f"    {f}" for f in nested]
        folders = sorted({PurePosixPath(f).parts[0] for f in nested})
        out.append("  For each file: pick an area (candidates by folder: " + ", ".join(folders) + ") and tags;")
        out.append("  ask the user before `area add` / `tag add` / `set`; then delete the file.")
        out.append(f"  Knowledge is English only; areas nest by dots (server.net); what one area and one tag serve "
                   f"(common text + tag text) <= {limits.LINES} lines of <= {limits.WIDTH} chars.")
        out.append("  To keep a file, add a glob for it to _echo/migrate-ignore.txt.")
    return out
