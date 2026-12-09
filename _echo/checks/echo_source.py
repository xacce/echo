"""echo repo, pre-commit: VERSION and migrations/ are valid, the installed copy in _echo/ matches the source,
installed bundles are at the source versions, knowledge text added to _echo/knowledge is marked local (a rule for
agents working on echo goes into bundles/)."""
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from echo_lib import bundles, source, versions  # noqa: E402
from echo_lib.project import Project  # noqa: E402

root = Path(os.environ.get("ECHO_ROOT") or Path.cwd())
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


def git(*args: str) -> str:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8")
    return r.stdout if r.returncode == 0 else ""


def lines_of(text: str) -> list[str]:
    return text.replace("\r\n", "\n").split("\n")


def sections(text: str) -> dict[str, list[str]]:
    """A knowledge file's texts by tag ('' = the common text)."""
    out: dict[str, list[str]] = {"": []}
    cur = ""
    for line in lines_of(text)[1:]:
        m = re.match(r"^#{1,6}\s+(.+?)\s*$", line)
        if m:
            cur = m.group(1)
            out.setdefault(cur, [])
        else:
            out[cur].append(line)
    return out


def delivered(path: str) -> bool:
    """The file is what an installed bundle delivers: its text lives in bundles/."""
    key = f"file:{path[len('_echo/'):]}"
    return any(bundles.desired(cat[n], rec[n].get("areas")).get(key) == bundles.current(proj, key)
               for n in rec if n in cat)


def unmarked_knowledge() -> list[str]:
    if not source.is_source(root):
        return []
    head = git("ls-tree", "-r", "--name-only", "HEAD", "--", "_echo/knowledge").split()
    old = {line.strip() for f in head for line in lines_of(git("show", f"HEAD:{f}"))}
    out = []
    for f in git("diff", "--cached", "--name-only", "--diff-filter=AM", "--", "_echo/knowledge").split():
        if not f.endswith(".md") or delivered(f):
            continue
        for tag, body in sections(git("show", f":{f}")).items():
            text = "\n".join(body)
            if any(l.strip() and l.strip() not in old for l in body) and not source.is_local(text):
                out.append(f"{f}: {('section ' + tag) if tag else 'common text'}")
    return out


added = unmarked_knowledge()
if added:
    problems.append("knowledge text added to _echo/knowledge that is not marked local (" + "; ".join(added) + "): "
                    "a rule for agents working on echo goes into bundles/ (the owning bundle's knowledge, with a "
                    f"version bump and a migration); a fact about this repository only: `set --local` ({source.LOCAL})")
for p in problems:
    print(p)
sys.exit(1 if problems else 0)
