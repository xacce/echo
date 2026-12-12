"""echo repo, pre-commit: VERSION and migrations/ are valid, the installed copy in _echo/ matches the source,
installed bundles are at the source versions, knowledge text added to _echo/knowledge is marked local (a rule for
agents working on echo goes into bundles/)."""
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from echo_lib import bundles, gitinfo, source, versions  # noqa: E402
from echo_lib.project import Project  # noqa: E402

if not hasattr(gitinfo, "worktree"):  # a bundle newer than the core: say what to do, never a traceback
    print("echo's core is older than this bundle: `python echo.py install <project>` first, then "
          "`python _echo/echo.py bundle upgrade`")
    sys.exit(1)

root = gitinfo.worktree()  # the worktree this check runs in, never the runner's ECHO_ROOT of the main checkout
proj = Project(root)
problems = versions.source_problems(root)

COPIES = [("echo.py", "_echo/echo.py"), ("VERSION", "_echo/VERSION"), ("echo_lib", "_echo/echo_lib"),
          ("bundles", "_echo/bundles")]
COPIES += [(f"migrations/{v}", f"_echo/migrations/{v}") for v in versions.released(root / "migrations")]


def files(d: Path) -> set[str]:
    return {p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file() and "__pycache__" not in p.parts}


def same(a: Path, b: Path) -> bool:
    return a.exists() and b.exists() and a.read_bytes().replace(b"\r\n", b"\n") == b.read_bytes().replace(b"\r\n", b"\n")


stale = []
for src, dst in COPIES:
    s, d = root / src, root / dst
    if s.is_file() or not s.exists():
        if not same(s, d):
            stale.append(dst)
    elif not d.is_dir() or files(s) != files(d) or not all(same(s / f, d / f) for f in files(s)):
        stale.append(dst)
extra = set(versions.released(root / "_echo/migrations")) - set(versions.released(root / "migrations"))
stale += [f"_echo/migrations/{v}" for v in sorted(extra)]
if stale:
    problems.append(f"the installed copy is stale ({', '.join(stale)}): run `python echo.py install .`")

cat, rec = bundles.catalog(root / "bundles"), bundles.load_record(proj)
old = [n for n in rec if n in cat and (rec[n]["version"] != cat[n].version
                                       or rec[n]["items"] != bundles.desired(cat[n], rec[n].get("areas")))]
if old:
    problems.append(f"installed bundles differ from the source ({', '.join(old)}): "
                    "run `python _echo/echo.py bundle upgrade`")


HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)")
HEADER = re.compile(r"^#{1,6}\s+\S")


def git(*args: str) -> bytes:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    return r.stdout if r.returncode == 0 else b""


def added_lines(*against: str) -> set[tuple[str, str]]:
    """(file, text) of every line the commit adds to _echo/knowledge, against HEAD or `against`. A file's first line
    (the area) and header lines (`## tag`) carry no text. The files come from `--name-only -z` and each is diffed
    on its own, so no file name (a space, a quote) can hide its lines; a name that is not readable is itself
    reported, as `(unreadable name)`."""
    out = set()
    names = git("diff", "--cached", "--name-only", "-z", "--no-renames", "--diff-filter=AM", *against, "--",
                "_echo/knowledge").decode("utf-8", "replace").split("\0")
    for path in filter(None, names):
        if "\ufffd" in path:
            out.add((path, "(unreadable name)"))
            continue
        if not path.endswith(".md"):
            continue
        diff = git("diff", "--cached", "-U0", "--no-renames", "--no-color", *against, "--", f":(literal){path}")
        n, in_hunk = 0, False
        for line in diff.decode("utf-8", "replace").replace("\r\n", "\n").split("\n"):
            if m := HUNK.match(line):
                n, in_hunk = int(m.group(1)), True
            elif in_hunk and line.startswith("+"):
                text = line[1:].strip()
                if n != 1 and text and not HEADER.match(text):
                    out.add((path, text))
                n += 1
    return out


def delivered(path: str) -> bool:
    """The staged file is exactly what an installed bundle delivers: its text lives in bundles/."""
    key = f"file:{path[len('_echo/'):]}"
    staged = bundles._hash(git("show", f":{path}"))
    return any(bundles.desired(cat[n], rec[n].get("areas")).get(key) == staged for n in rec if n in cat)


def unmarked_knowledge() -> list[str]:
    """Every line the commit adds to the knowledge, unless a bundle delivers its file, starts with the local mark.
    A merge commit is judged by what is new against both parents."""
    if not source.is_source(root):
        return []
    new = added_lines()
    if git("rev-parse", "-q", "--verify", "MERGE_HEAD").strip():
        new &= added_lines("MERGE_HEAD")
    bad: dict[str, list[str]] = {}
    for path, text in sorted(new):
        if not source.is_local(text) and not delivered(path):
            bad.setdefault(path, []).append(text)
    return [f"{path}: {len(lines)} unmarked line(s), e.g. {lines[0][:60]}" for path, lines in bad.items()]


unmarked = unmarked_knowledge()
if unmarked:
    problems.append("knowledge text added to _echo/knowledge that is not marked local (" + "; ".join(unmarked) + "): "
                    "a rule for agents working on echo goes into bundles/ (the owning bundle's knowledge, with a "
                    "version bump and a migration); a fact about this repository only: `set --local` (every line "
                    f"starts with {source.LOCAL})")
for p in problems:
    print(p)
sys.exit(1 if problems else 0)
