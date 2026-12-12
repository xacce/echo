"""Echo's own version and migrations.

Echo source: `VERSION` (X.Y.Z), `migrations/<X.Y.Z>/*.md` (released), `migrations/unreleased/*.md` (merged,
not yet released). A migration file: first line `bump: patch|minor|major`, then instructions for the agent that
updates a project to this change. A release takes the biggest bump, moves `unreleased/` to the new version.

In a project: `_echo/VERSION` and `_echo/migrations/` are copied by install; `_echo/migrated` is the version
whose migrations the project has applied. Migrations above it and up to `_echo/VERSION` are pending.

A project's own versions (core): `versioning` in `_echo/config.json`, `{"scheme": S, "bump": "SCRIPT [ARG ..]"}`.
Schemes: `semver` (X.Y.Z; the bump comes from the caller, else from the bump script, a .py inside `_echo/` that
prints patch|minor|major, or nothing when there is nothing to release), `calver` (YYYY.MM.DD.N, N counts the
versions of the day from 1), `counter` (1, 2, 3 ...). A version is the tag `v<version>`; the last one is the
highest such tag reachable from HEAD. `make` (on the staging branch, current with origin) fires
`echo:new-version VERSION BASE` (subscribers prepare it and may commit), tags the resulting HEAD, pushes, then
fires `echo:version-published VERSION COMMIT` (subscribers publish it: a GitHub release, a package).
"""
import re
import shlex
import subprocess
import sys
from datetime import date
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
            elif d.name != UNRELEASED and parse(d.name) > cur and any(d.iterdir()):  # empty: a release undone by git
                errs.append(f"migrations/{d.name}: above VERSION {v}")
            else:
                for f in sorted(d.iterdir()):
                    if f.suffix != ".md":
                        errs.append(f"migrations/{d.name}/{f.name}: only .md files")
                    else:
                        errs += [f"migrations/{d.name}/{e}" for e in check_migration(f)[1]]
    return errs


def unreleased_bump(root: Path) -> str | None:
    """The biggest bump of migrations/unreleased/ (major beats minor beats patch); None when it is empty."""
    errs = source_problems(root)
    if errs:
        raise EchoError("fix first:\n" + "\n".join(errs))
    src = root / "migrations" / UNRELEASED
    bumps = [check_migration(f)[0] for f in sorted(src.glob("*.md"))] if src.exists() else []
    return max(bumps, key=BUMPS.index) if bumps else None


def release(root: Path, version: str | None = None) -> tuple[str, list[str]]:
    """Moves migrations/unreleased/* to migrations/<new version>/ and writes VERSION. Returns (version, files).
    The version is VERSION bumped by the biggest bump, unless the caller gives it (it must be above VERSION)."""
    errs = source_problems(root)
    if errs:
        raise EchoError("fix first:\n" + "\n".join(errs))
    src = root / "migrations" / UNRELEASED
    files = sorted(src.glob("*.md")) if src.exists() else []
    if not files:
        raise EchoError(f"nothing to release: migrations/{UNRELEASED}/ is empty")
    old = read_version(root / "VERSION")
    if version is None:
        new = bumped(old, max((check_migration(f)[0] for f in files), key=BUMPS.index))
    elif parse(version) <= parse(old):
        raise EchoError(f"version {version} (from the highest v* tag reachable from HEAD) is not above VERSION {old}: "
                        f"the VERSION file is ahead of the tags; is the tag v{old} lost, unpushed or not fetched "
                        f"(`git fetch --tags origin`)?")
    else:
        new = version
    dst = root / "migrations" / new
    dst.mkdir(parents=True, exist_ok=True)  # empty (source_problems): left by an undone try
    for f in files:
        f.rename(dst / f.name)
    write_text(root / "VERSION", new + "\n")
    return new, [f.name for f in files]


# --- a project's versions (core) -----------------------------------------------------------------------------

SCHEMES = {"semver": VERSION_RE, "calver": re.compile(r"^(\d{4})\.(\d{2})\.(\d{2})\.(\d+)$"),
           "counter": re.compile(r"^(\d+)$")}
NEW_VERSION = "echo:new-version"
PUBLISHED = "echo:version-published"


def versioning(project) -> tuple[str, str | None]:
    """(scheme, bump script line) from `versioning` in _echo/config.json; default semver, no script."""
    cfg = project.config().get("versioning", {})
    if not isinstance(cfg, dict):
        raise EchoError("_echo/config.json: versioning must be an object")
    unknown = sorted(set(cfg) - {"scheme", "bump"})
    if unknown:
        raise EchoError(f"_echo/config.json: versioning has unknown keys {unknown}; only ['scheme', 'bump']")
    scheme, bump = cfg.get("scheme", "semver"), cfg.get("bump")
    if scheme not in SCHEMES:
        raise EchoError(f"_echo/config.json: versioning.scheme must be one of {', '.join(SCHEMES)}, not {scheme!r}")
    if bump is not None and (not isinstance(bump, str) or not bump.strip()):
        raise EchoError('_echo/config.json: versioning.bump must be a script line, e.g. "scripts/bump.py"')
    return scheme, bump


def _key(scheme: str, v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in SCHEMES[scheme].match(v).groups())


def tagged(project, scheme: str, ref: str = "HEAD") -> list[str]:
    """The project's versions: tags `v<version>` of the scheme reachable from `ref`, lowest first. A tag on a side
    branch is not a version of this line."""
    tags = gitinfo._git(project.root, "tag", "--list", "--merged", ref, "v*").split()
    return sorted((t[1:] for t in tags if SCHEMES[scheme].match(t[1:])), key=lambda v: _key(scheme, v))


def next_after(scheme: str, versions: list[str], bump: str | None = None, today: date | None = None) -> str:
    """The version after `versions` (the scheme's, any order)."""
    keys = sorted(_key(scheme, v) for v in versions)
    if scheme == "counter":
        return str(keys[-1][0] + 1 if keys else 1)
    if scheme == "calver":
        d = today or date.today()
        n = max((k[3] for k in keys if k[:3] == (d.year, d.month, d.day)), default=0)
        return f"{d:%Y.%m.%d}.{n + 1}"
    if bump not in BUMPS:
        raise EchoError(f"semver needs a bump ({'|'.join(BUMPS)}), got {bump!r}")
    return bumped(show(keys[-1]) if keys else "0.0.0", bump)


def project_bump(project, line: str) -> str | None:
    """Runs the bump script; it prints patch|minor|major, or nothing when there is nothing to release."""
    script, *args = shlex.split(line)
    path = triggers.script_path(project, script)
    if not path.exists():
        raise EchoError(f"versioning.bump: no script _echo/{script}")
    r = subprocess.run([sys.executable, str(path), *args], cwd=project.root, capture_output=True, text=True,
                       encoding="utf-8", env=triggers.script_env(project, "versioning.bump"))
    out = r.stdout.strip()
    if r.returncode != 0:
        raise EchoError(f"versioning.bump {line}: {(r.stderr.strip() or out) or f'exit code {r.returncode}'}")
    if out and out not in BUMPS:
        raise EchoError(f"versioning.bump {line}: printed {out!r}, expected {'|'.join(BUMPS)} or nothing")
    return out or None


def next_version(project, bump: str | None = None, today: date | None = None) -> str:
    """The project's next version. semver: the bump is the caller's, else the bump script's."""
    scheme, line = versioning(project)
    if scheme == "semver" and bump is None:
        if line is None:
            raise EchoError("semver needs a bump: pass --bump patch|minor|major or set versioning.bump in "
                            "_echo/config.json")
        bump = project_bump(project, line)
        if bump is None:
            raise NothingToRelease(f"nothing to release ({line} printed no bump)")
    return next_after(scheme, tagged(project, scheme), bump, today)


class NothingToRelease(EchoError):
    """No version to make: not a failure (`version next|make` exit with NOTHING_EXIT)."""


NOTHING_EXIT = 3


def _has_origin(root: Path) -> bool:
    return "origin" in gitinfo._git(root, "remote").split()


def _untracked(root: Path) -> set[str]:
    """Untracked files, and folders whose whole content is untracked (`dir/`): a new folder is cleaned whole, so
    no empty folder stays behind (an empty migrations/<version>/ would stop the next try)."""
    files = gitinfo._git(root, "ls-files", "--others", "--exclude-standard").splitlines()
    # empty folders are not listed: git does not track them (migrations/unreleased/ is empty after a release)
    dirs = gitinfo._git(root, "ls-files", "--others", "--exclude-standard", "--directory",
                        "--no-empty-directory").splitlines()
    return set(files) | set(dirs)


def _new_untracked(root: Path, before: set[str]) -> list[str]:
    new = _untracked(root) - before
    dirs = [d for d in new if d.endswith("/")]
    return sorted(p for p in new if not any(p != d and p.startswith(d) for d in dirs))


def _fails(trigger: str, errors: list[str]) -> str:
    return f"{len(errors)} {trigger} script(s) failed:\n" + "\n".join(f"FAIL {e}" for e in errors)


def _undo(root: Path, base: str, before: set[str]) -> str:
    """What the echo:new-version scripts left behind, and the exact commands that drop it."""
    moved = gitinfo.head_sha(root) != base
    dirty = bool(gitinfo._git(root, "status", "--porcelain", "--untracked-files=no"))
    new = _new_untracked(root, before)
    if not (moved or dirty or new):
        return "Nothing is tagged or pushed; the tree is as it was."
    steps = [f"git reset --hard {base}"] if moved or dirty else []
    steps += [f"git clean -fd -- {shlex.join(new)}"] if new else []
    left = ", ".join(x for x, on in (("commits on top of the base", moved), ("uncommitted changes", dirty),
                                     (f"{len(new)} new file(s) or folder(s)", new)) if on)
    return f"Nothing is tagged or pushed. The scripts left {left}; to drop them: `{' && '.join(steps)}`"


def _publish_hint(staging: str, tag: str, version: str, commit: str) -> str:
    return (f"push by hand: `git push origin {staging} refs/tags/{tag}`, then publish: "
            f"`python _echo/echo.py trigger run {PUBLISHED} -- {version} {commit}`")


def _push_failed(r: subprocess.CompletedProcess, staging: str, tag: str, version: str, base: str, commit: str) -> str:
    said = "\n".join(x for x in (r.stdout.strip(), r.stderr.strip()) if x)
    head = f"{tag} is tagged at {commit[:12]} but the push failed:\n{said}\n"
    # `--porcelain`: a refused ref is `!\t<src>:<dst>\t[rejected] (<reason>)`; non-fast-forward or fetch first
    # means origin's staging moved since the fetch (another clone pushed): this commit can never go there
    if any(line.startswith("!") and f":refs/heads/{staging}\t[rejected]" in line for line in r.stdout.splitlines()):
        return (head + f"origin/{staging} moved since the fetch (another clone pushed), so this version cannot be "
                f"pushed. Drop it and make it again on the new {staging}: `git tag -d {tag} && git reset --hard {base} "
                f"&& git pull --ff-only origin {staging}`, then `python _echo/echo.py version make` again")
    return (head + "If origin accepts the push (a network or account error, fixed now): "
            + _publish_hint(staging, tag, version, commit)
            + f". If origin refuses it, drop the version: `git tag -d {tag} && git reset --hard {base}`")


def make(project, bump: str | None = None, today: date | None = None) -> tuple[str, str]:
    """Makes the next version on the staging branch; returns (version, the tagged commit).

    1. Refuses off the staging branch, with uncommitted changes, when HEAD already has a version, and (with an
       origin) when the staging branch is behind origin's after `git fetch --tags`: nothing is touched.
    2. Fires `echo:new-version VERSION BASE` (BASE: HEAD now). Subscribers prepare the version and may commit on
       top, any number of them, and must commit what they write. A failure, or uncommitted changes or new files
       left: nothing is tagged, the message gives the commands that drop what they left.
    3. Tags the resulting HEAD `v<version>` and pushes the staging branch and the tag to origin. A failed push
       says how to push and publish by hand; refused as non-fast-forward (origin moved since the fetch), how to
       drop the version and make it again.
    4. Fires `echo:version-published VERSION COMMIT` (COMMIT: the tagged one, on origin by now).
    Every failure raises EchoError with the state and the recovery."""
    root = project.root
    staging, branch = project.branch("staging"), gitinfo._git(root, "branch", "--show-current")
    if branch != staging:
        raise EchoError(f"a version is made on the staging branch {staging!r}, not on {branch or 'a detached HEAD'!r}")
    if gitinfo._git(root, "status", "--porcelain", "--untracked-files=no"):
        raise EchoError("uncommitted changes")
    origin = _has_origin(root)
    if origin:
        # origin without the staging branch yet: nothing to be behind, the push creates it
        on_origin = gitinfo._git(root, "ls-remote", "--heads", "origin", f"refs/heads/{staging}")
        gitinfo._git(root, "fetch", "-q", "--tags", "origin", *([staging] if on_origin else []))
        behind = gitinfo._git(root, "rev-list", "--count", f"HEAD..refs/remotes/origin/{staging}") if on_origin else "0"
        if int(behind):
            raise EchoError(f"{staging} is {behind} commit(s) behind origin/{staging}: "
                            f"`git pull --ff-only origin {staging}` first; nothing was done")
    scheme = versioning(project)[0]
    base = gitinfo.head_sha(root)
    done = [t for t in gitinfo._git(root, "tag", "--points-at", base).split()
            if t.startswith("v") and SCHEMES[scheme].match(t[1:])]
    if done:
        pushed = origin and gitinfo._git(root, "ls-remote", "--tags", "origin", f"refs/tags/{done[0]}")
        hint = "" if pushed or not origin else (" and is not on origin: "
                                                + _publish_hint(staging, done[0], done[0][1:], base))
        raise EchoError(f"HEAD is already {done[0]}{hint}")
    version = next_version(project, bump, today)
    tag = f"v{version}"
    if gitinfo._git(root, "tag", "--list", tag):
        raise EchoError(f"tag {tag} already exists but is not reachable from HEAD (a side branch?): "
                        f"`git tag -d {tag}` if it is a leftover")
    before = _untracked(root)
    errors = triggers.run(project, NEW_VERSION, [version, base])
    if errors:
        raise EchoError(f"v{version}: {_fails(NEW_VERSION, errors)}\n{_undo(root, base, before)}")
    if gitinfo._git(root, "status", "--porcelain", "--untracked-files=no") or _new_untracked(root, before):
        # a file written and not committed would be missing from the tagged commit
        raise EchoError(f"v{version}: the {NEW_VERSION} scripts left uncommitted changes or new files; nothing is "
                        f"tagged, commit them in the script\n{_undo(root, base, before)}")
    commit = gitinfo.head_sha(root)
    gitinfo._git(root, "tag", tag, commit)
    if origin:
        r = subprocess.run(["git", "-C", str(root), "push", "--porcelain", "origin", staging, f"refs/tags/{tag}"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise EchoError(_push_failed(r, staging, tag, version, base, commit))
    errors = triggers.run(project, PUBLISHED, [version, commit])
    if errors:
        pushed = " and pushed" if origin else ""
        raise EchoError(f"{tag} is made at {commit[:12]}{pushed}; {_fails(PUBLISHED, errors)}\n"
                        f"rerun them when fixed: `python _echo/echo.py trigger run {PUBLISHED} -- {version} {commit}`")
    return version, commit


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
