"""Echo's own version and migrations.

Echo source: `VERSION` (X.Y.Z), `migrations/<X.Y.Z>/*.md` (released), `migrations/unreleased/*.md` (merged,
not yet released). A migration file: first line `bump: patch|minor|major`, then instructions for the agent that
updates a project to this change. A release takes the biggest bump, moves `unreleased/` to the new version.

In a project: `_echo/VERSION` and `_echo/migrations/` are copied by install; `_echo/migrated` is the version
whose migrations the project has applied. Migrations above it and up to `_echo/VERSION` are pending.
"""
import re
from pathlib import Path

from .errors import EchoError, has_cyrillic
from .project import write_text

BUMPS = ("patch", "minor", "major")
VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
BUMP_RE = re.compile(r"^bump:\s*(\S+)\s*$")
UNRELEASED = "unreleased"
TEXT_LIMIT = 1500


def parse(v: str) -> tuple[int, int, int]:
    m = VERSION_RE.match(v.strip())
    if not m:
        raise EchoError(f"bad version {v.strip()!r}: expected X.Y.Z")
    return tuple(int(x) for x in m.groups())


def show(v: tuple[int, int, int]) -> str:
    return ".".join(map(str, v))


def bumped(v: str, bump: str) -> str:
    major, minor, patch = parse(v)
    return show({"major": (major + 1, 0, 0), "minor": (major, minor + 1, 0), "patch": (major, minor, patch + 1)}[bump])


def read_version(path: Path) -> str | None:
    return path.read_text(encoding="utf-8-sig").strip() if path.exists() else None


def check_migration(path: Path) -> tuple[str | None, list[str]]:
    """Returns (bump, errors)."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    m = BUMP_RE.match(lines[0]) if lines else None
    errs = []
    if not m or m.group(1) not in BUMPS:
        errs.append(f"{path.name}: first line must be `bump: {'|'.join(BUMPS)}`")
    text = "\n".join(lines[1:]).strip()
    if not text:
        errs.append(f"{path.name}: no instructions after the bump line")
    if len(text) > TEXT_LIMIT:
        errs.append(f"{path.name}: {len(text)} > {TEXT_LIMIT} chars")
    if has_cyrillic(text):
        errs.append(f"{path.name}: cyrillic is not allowed")
    return (m.group(1) if m and not errs else None), errs


def released(migrations: Path) -> list[str]:
    if not migrations.exists():
        return []
    return sorted((d.name for d in migrations.iterdir() if d.is_dir() and VERSION_RE.match(d.name)), key=parse)


# --- echo source ----------------------------------------------------------------------------------------------

def source_problems(root: Path) -> list[str]:
    v = read_version(root / "VERSION")
    if v is None:
        return ["VERSION is missing"]
    try:
        cur = parse(v)
    except EchoError as e:
        return [f"VERSION: {e}"]
    errs = []
    mig = root / "migrations"
    if mig.exists():
        for d in sorted(mig.iterdir()):
            if not d.is_dir():
                errs.append(f"migrations/{d.name}: only folders (versions, {UNRELEASED}) belong here")
            elif d.name != UNRELEASED and not VERSION_RE.match(d.name):
                errs.append(f"migrations/{d.name}: folder name must be a version or {UNRELEASED}")
            elif d.name != UNRELEASED and parse(d.name) > cur:
                errs.append(f"migrations/{d.name}: above VERSION {v}")
            else:
                for f in sorted(d.iterdir()):
                    if f.suffix != ".md":
                        errs.append(f"migrations/{d.name}/{f.name}: only .md files")
                    else:
                        errs += [f"migrations/{d.name}/{e}" for e in check_migration(f)[1]]
    return errs


def release(root: Path) -> tuple[str, list[str]]:
    """Moves migrations/unreleased/* to migrations/<new version>/ and writes VERSION. Returns (version, files)."""
    errs = source_problems(root)
    if errs:
        raise EchoError("fix first:\n" + "\n".join(errs))
    src = root / "migrations" / UNRELEASED
    files = sorted(src.glob("*.md")) if src.exists() else []
    if not files:
        raise EchoError(f"nothing to release: migrations/{UNRELEASED}/ is empty")
    bump = max((check_migration(f)[0] for f in files), key=BUMPS.index)
    new = bumped(read_version(root / "VERSION"), bump)
    dst = root / "migrations" / new
    dst.mkdir(parents=True)
    for f in files:
        f.rename(dst / f.name)
    write_text(root / "VERSION", new + "\n")
    return new, [f.name for f in files]


# --- installed project ----------------------------------------------------------------------------------------

def installed(project) -> str | None:
    return read_version(project.echo_dir / "VERSION")


def migrated(project) -> str | None:
    return read_version(project.echo_dir / "migrated")


def set_migrated(project, v: str) -> None:
    write_text(project.echo_dir / "migrated", v + "\n")


def pending(project) -> list[Path]:
    """Migration files above `_echo/migrated` and up to `_echo/VERSION`, oldest first."""
    have, done = installed(project), migrated(project)
    if have is None:
        return []
    low, high = parse(done or "0.0.0"), parse(have)
    mig = project.echo_dir / "migrations"
    return [f for v in released(mig) if low < parse(v) <= high for f in sorted((mig / v).glob("*.md"))]


def problems(project) -> list[str]:
    files = pending(project)
    if not files:
        return []
    return [f"echo was updated to {installed(project)}; {len(files)} migration(s) since {migrated(project) or '0.0.0'} "
            "are not applied: run `python _echo/echo.py migrations`"]
