"""echo repo, pre-commit: VERSION and migrations/ are valid, the installed copy in _echo/ matches the source,
installed bundles are at the source versions."""
import filecmp
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from echo_lib import bundles, versions  # noqa: E402
from echo_lib.project import Project  # noqa: E402

root = Path(os.environ.get("ECHO_ROOT") or Path.cwd())
proj = Project(root)
problems = versions.source_problems(root)

COPIES = [("echo.py", "_echo/echo.py"), ("VERSION", "_echo/VERSION"), ("echo_lib", "_echo/echo_lib"),
          ("bundles", "_echo/bundles"), ("skills/echo", ".claude/skills/echo"),
          ("skills/echo-hints", ".claude/skills/echo-hints")]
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
old = [n for n in rec if n in cat and (rec[n]["version"] != cat[n].version or rec[n]["items"] != bundles.desired(cat[n]))]
if old:
    problems.append(f"installed bundles differ from the source ({', '.join(old)}): "
                    "run `python _echo/echo.py bundle upgrade`")
for p in problems:
    print(p)
sys.exit(1 if problems else 0)
