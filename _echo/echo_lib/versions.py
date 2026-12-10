"""Echo's own version and migrations.

Echo source: `VERSION` (X.Y.Z), `migrations/<X.Y.Z>/*.md` (released), `migrations/unreleased/*.md` (merged,
not yet released). A migration file: first line `bump: patch|minor|major`, then instructions for the agent that
updates a project to this change. A release takes the biggest bump, moves `unreleased/` to the new version.

In a project: `_echo/VERSION` and `_echo/migrations/` are copied by install; `_echo/migrated` is the version
whose migrations the project has applied. Migrations above it and up to `_echo/VERSION` are pending.
"""
import os
import re
import shlex
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from . import gitinfo, triggers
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


def _unreleased(root: Path) -> list[Path]:
    errs = source_problems(root)
    if errs:
        raise EchoError("fix first:\n" + "\n".join(errs))
    src = root / "migrations" / UNRELEASED
    files = sorted(src.glob("*.md")) if src.exists() else []
    if not files:
        raise EchoError(f"nothing to release: migrations/{UNRELEASED}/ is empty")
    return files


def unreleased_bump(root: Path) -> str:
    """The biggest bump of migrations/unreleased/ (major beats minor beats patch)."""
    return max((check_migration(f)[0] for f in _unreleased(root)), key=BUMPS.index)


def release(root: Path, version: str | None = None) -> tuple[str, list[str]]:
    """Moves migrations/unreleased/* to migrations/<new version>/ and writes VERSION. Returns (version, files).
    `version`: the version the core made from the `v*` tags; it must be the highest other tag with the bump, and
    VERSION becomes it (VERSION is an output, never the base). Without it: VERSION with the bump."""
    files = _unreleased(root)
    bump = unreleased_bump(root)
    if version is None:
        new = bumped(read_version(root / "VERSION"), bump)
    else:
        prev = show(max((parse(t) for t in version_tags(root) if t != version and VERSION_RE.match(t)),
                        default=(0, 0, 0)))
        if bumped(prev, bump) != version:
            raise EchoError(f"the highest tag v{prev} with the bump {bump} gives {bumped(prev, bump)}, not {version}")
        new = version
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


# --- the project's versions -----------------------------------------------------------------------------------

SCHEMES = ("semver", "calver", "counter")
SCHEME_RES = {"semver": VERSION_RE, "calver": re.compile(r"^(\d{4})\.(\d{2})\.(\d{2})\.([1-9]\d*)$"),
              "counter": re.compile(r"^([1-9]\d*)$")}
NEW_VERSION = "echo:new-version"
VERSION_PUBLISHED = "echo:version-published"
PUSH_ENV = "ECHO_PR_PUSH"  # the pre-push check lets a push with it through (the pr bundle's `pr open` sets it too)


def versioning(project) -> tuple[str, list[str] | None]:
    """`versioning` in _echo/config.json: a scheme, or `{"scheme": S, "bump": "SCRIPT [ARG ...]"}`. semver: X.Y.Z,
    the bump from the caller, else the script (inside _echo/, `/` in paths) prints patch|minor|major. calver:
    YYYY.MM.DD.N, N counts the versions within the day (UTC). counter: 1, 2, 3..."""
    v = project.config().get("versioning")
    if v is None:
        raise EchoError(f"no versioning scheme: set `versioning` in _echo/config.json to {', '.join(SCHEMES)}")
    if isinstance(v, str):
        v = {"scheme": v}
    if not isinstance(v, dict) or v.get("scheme") not in SCHEMES:
        raise EchoError(f"_echo/config.json: versioning.scheme must be one of {', '.join(SCHEMES)}")
    bump = v.get("bump")
    if bump is None:
        return v["scheme"], None
    if v["scheme"] != "semver" or not isinstance(bump, str) or not bump.strip():
        raise EchoError("_echo/config.json: versioning.bump is a script line, and only semver takes a bump")
    if "\\" in bump:  # shlex reads a backslash as an escape: a Windows path would silently become another one
        raise EchoError(f"_echo/config.json: versioning.bump: write paths with /, not \\: {bump!r}")
    return v["scheme"], shlex.split(bump)


def scheme_key(scheme: str, v: str) -> tuple[int, ...] | None:
    m = SCHEME_RES[scheme].match(v)
    return tuple(int(x) for x in m.groups()) if m else None


def next_version(scheme: str, existing: list[str], bump: str | None = None, today: date | None = None) -> str:
    """The version after the highest of `existing` (versions without `v`; those of other schemes are ignored, so a
    project that switches its scheme starts the new one from its first version)."""
    keys = [k for k in (scheme_key(scheme, v) for v in existing) if k]
    if scheme == "semver":
        if bump not in BUMPS:
            raise EchoError(f"semver needs a bump ({'|'.join(BUMPS)}): pass --bump or set versioning.bump")
        return bumped(show(max(keys, default=(0, 0, 0))), bump)
    if bump:
        raise EchoError(f"{scheme} takes no bump")
    if scheme == "counter":
        return str(max(keys, default=(0,))[0] + 1)
    d = today or datetime.now(timezone.utc).date()
    n = max((k[3] for k in keys if k[:3] == (d.year, d.month, d.day)), default=0)
    return f"{d.year:04}.{d.month:02}.{d.day:02}.{n + 1}"


def version_tags(root: Path, at: str | None = None) -> list[str]:
    """The versions of the `v<version>` tags (only those on commit `at` when given)."""
    out = gitinfo.git(root, "tag", "-l", "v*", *(["--points-at", at] if at else []))
    return [t[1:] for t in out.split()]


def _bump(project, cmd: list[str]) -> str:
    path = triggers.script_path(project, cmd[0])
    r = subprocess.run([sys.executable, str(path), *cmd[1:]], cwd=project.root, capture_output=True,
                       env={**os.environ, "ECHO_ROOT": str(project.root), "PYTHONIOENCODING": "utf-8"})
    out = r.stdout.decode("utf-8", "replace").strip()
    if r.returncode != 0:
        err = (out + "\n" + r.stderr.decode("utf-8", "replace")).strip()
        raise EchoError(f"versioning.bump {shlex.join(cmd)}: {err or f'exit code {r.returncode}'}")
    if out not in BUMPS:
        raise EchoError(f"versioning.bump {shlex.join(cmd)} printed {out!r}, not {'|'.join(BUMPS)}")
    return out


def has_origin(root: Path) -> bool:
    return "origin" in gitinfo.git(root, "remote").split()


def staging_here(project) -> str:
    """The staging branch, when it is checked out; versions are made only there."""
    staging = project.branch("staging")
    here = gitinfo.git(project.root, "branch", "--show-current")
    if here != staging:
        raise EchoError(f"versions are made only on the staging branch {staging!r} "
                        f"(`branches.staging` in _echo/config.json), not on {repr(here) if here else 'a detached HEAD'}")
    return staging


def pending_message(version: str) -> str:
    return (f"v{version} was made here and is not pushed: its {NEW_VERSION} subscribers failed. Fix them, then "
            f"`python _echo/echo.py new-version --resume {version}`")


def prepare(project, staging: str, strict: bool = True, resume: str | None = None) -> None:
    """On the staging branch: origin's tags known, the branch not behind origin, no version made here and left
    unpushed (but `resume`); `strict` (a version is made): nothing uncommitted."""
    root = project.root
    if strict and gitinfo.git(root, "status", "--porcelain", "--untracked-files=no"):
        raise EchoError("uncommitted changes: commit them first")
    if not has_origin(root):
        return
    gitinfo.git(root, "fetch", "-q", "--tags", "origin")
    ref = gitinfo.fetch_branch(root, staging, "staging")
    if subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", ref, "HEAD"]).returncode != 0:
        raise EchoError(f"{staging} is behind {ref}: pull first")
    scheme, _ = versioning(project)
    remote = {line.rsplit("/", 1)[-1].removesuffix("^{}")[1:]
              for line in gitinfo.git(root, "ls-remote", "--tags", "origin", "v*").splitlines()}
    unpushed = sorted((v for v in version_tags(root) if scheme_key(scheme, v) and v not in remote and v != resume),
                      key=lambda v: scheme_key(scheme, v))
    if unpushed:
        raise EchoError(pending_message(unpushed[-1]))


def check_head(project) -> None:
    """HEAD carries no version tag yet (of any scheme: a scheme switch does not version a commit twice)."""
    on_head = version_tags(project.root, "HEAD")
    if on_head:
        raise EchoError(f"HEAD is already v{on_head[0]}: nothing new to version (if its {NEW_VERSION} subscribers "
                        f"failed: `python _echo/echo.py new-version --resume {on_head[0]}`)")


def next_of(project, bump: str | None = None) -> str:
    """The project's next version: its scheme over the `v*` tags; semver's bump from `bump`, else the script."""
    scheme, script = versioning(project)
    if scheme == "semver" and bump is None and script:
        bump = _bump(project, script)
    return next_version(scheme, version_tags(project.root), bump)


def make(project, version: str) -> tuple[str, list[str]]:
    """On the staging branch: tags HEAD `v<version>` and fires `echo:new-version VERSION COMMIT`. Returns (commit,
    the subscribers' errors). A subscriber may commit on top and move the tag onto its commit; it never pushes."""
    staging_here(project)
    check_head(project)
    if version in version_tags(project.root):
        raise EchoError(f"tag v{version} exists")
    commit = gitinfo.head_sha(project.root)
    gitinfo.git(project.root, "tag", f"v{version}", commit)
    return commit, triggers.run(project, NEW_VERSION, [version, commit])


def resume(project, version: str) -> tuple[str, list[str]]:
    """Fires `echo:new-version` again for `v<version>` made here (its subscribers failed): VERSION and the commit
    the tag is on. Every subscriber runs again, so each must skip what it has done."""
    staging_here(project)
    if version not in version_tags(project.root):
        raise EchoError(f"no tag v{version} here to resume")
    commit = gitinfo.verify_sha(project.root, f"v{version}")
    return commit, triggers.run(project, NEW_VERSION, [version, commit])


def publish(project, version: str) -> tuple[bool, str, list[str]]:
    """After `echo:new-version`: pushes the staging branch and `v<version>` to origin (when there is one), then
    fires `echo:version-published VERSION COMMIT`. Returns (pushed, the tag's commit, the subscribers' errors)."""
    root = project.root
    staging = staging_here(project)
    commit = gitinfo.verify_sha(root, f"v{version}")
    pushed = has_origin(root)
    if pushed:
        r = subprocess.run(["git", "-C", str(root), "push", "-q", "origin", staging, f"refs/tags/v{version}"],
                           capture_output=True, text=True, env={**os.environ, PUSH_ENV: "1"})
        if r.returncode != 0:
            raise EchoError(f"git push origin {staging} v{version}: {(r.stderr or r.stdout).strip()}\n"
                            f"v{version} is made here, not pushed: push them, then "
                            f"`python _echo/echo.py trigger run {VERSION_PUBLISHED} -- {version} {commit}`")
    return pushed, commit, triggers.run(project, VERSION_PUBLISHED, [version, commit])
