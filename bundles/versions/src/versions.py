"""The project's versions: a version is the tag `v<version>` of the scheme (setting `scheme`); the last one is the
highest such tag reachable from the ref. Schemes: `semver` (X.Y.Z; the bump is the caller's, else a patch
when `versions:notes` says something waits for the next version: a minor or a major is only ever the caller's
`--bump`), `calver` (YYYY.MM.DD.N, N counts the versions of the day
from 1), `counter` (1, 2, 3 ...).

`make` (on the staging branch, a pr setting, current with origin) asks `versions:new-version` {version, base} (its
handlers prepare the version and may commit on top), tags the resulting HEAD, pushes the staging branch and the tag,
then calls `versions:published` {version, commit} (its handlers publish: a GitHub release, a package). Every failure
says the state and the way back.

A caller that may be stopped or fail halfway gives `make` a key of its own: the ref `refs/echo/versions/<key>/<tag>` is
made in one transaction with the tag and holds the very same object (a signed tag's own, not only its commit), so
`made` answers which version that caller made, and only that: never a tag that was there already, came from another
clone or took the tag's place later. The refs are the clone's own, never pushed."""
import os
import re
import shlex
import subprocess
import tempfile
from datetime import date

from echo_ext.pr import branches

BUMPS = ("patch", "minor", "major")
SCHEMES = {"semver": re.compile(r"^(\d+)\.(\d+)\.(\d+)$"), "calver": re.compile(r"^(\d{4})\.(\d{2})\.(\d{2})\.(\d+)$"),
           "counter": re.compile(r"^(\d+)$")}
NEW_VERSION = "versions:new-version"
PUBLISHED = "versions:published"
NOTES = "versions:notes"
NOTHING_EXIT = 3  # `next` and `make` when there is nothing to release, `made` when the key made no version
MADE = "refs/echo/versions"  # /<key>/<tag> -> what the tag holds: the version `make --key` made
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*$")
CLIENT = "python _echo/client/echo.py"


def scheme(api) -> str:
    return api.of("versions").settings["scheme"]


def _key(scheme_: str, v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in SCHEMES[scheme_].match(v).groups())


def bumped(v: str, bump: str) -> str:
    major, minor, patch = _key("semver", v)
    return ".".join(map(str, {"major": (major + 1, 0, 0), "minor": (major, minor + 1, 0),
                              "patch": (major, minor, patch + 1)}[bump]))


def tagged(api, scheme_: str, ref: str = "HEAD") -> list[str]:
    """The project's versions: tags `v<version>` of the scheme reachable from `ref`, lowest first. A tag on a side
    branch is not a version of this line."""
    tags = api.git("tag", "--list", "--merged", ref, "v*").split()
    return sorted((t[1:] for t in tags if SCHEMES[scheme_].match(t[1:])), key=lambda v: _key(scheme_, v))


def next_after(scheme_: str, versions: list[str], bump: str | None = None, today: date | None = None) -> str:
    """The version after `versions` (the scheme's, any order)."""
    keys = sorted(_key(scheme_, v) for v in versions)
    if scheme_ == "counter":
        return str(keys[-1][0] + 1 if keys else 1)
    if scheme_ == "calver":
        d = today or date.today()
        n = max((k[3] for k in keys if k[:3] == (d.year, d.month, d.day)), default=0)
        return f"{d:%Y.%m.%d}.{n + 1}"
    if bump not in BUMPS:
        raise ValueError(f"semver needs a bump ({'|'.join(BUMPS)}), got {bump!r}")
    return bumped(".".join(map(str, keys[-1])) if keys else "0.0.0", bump)


class NothingToRelease(Exception):
    """No version to make: not a failure (`next` and `make` exit with NOTHING_EXIT)."""


def notes(api, ref: str) -> list[dict]:
    """What waits for the next version at `ref`, every contribution's in order: [{id, title, bump}]."""
    return [n for _, found in api.point(NOTES).call({"ref": ref}) for n in found]


AUTO_BUMP = "patch"  # what waits makes a patch; a minor or a major is the caller's decision, never automatic


def auto_bump(found: list[dict]) -> str | None:
    """The bump of a semver version nobody named one for: a patch when anything waits."""
    return AUTO_BUMP if found else None


def next_version(api, bump: str | None = None, ref: str = "HEAD", today: date | None = None) -> str:
    """The project's next version after the versions reachable from `ref`. semver: the bump is the caller's, else a
    patch when `versions:notes` names anything at `ref`."""
    s = scheme(api)
    if s == "semver" and bump is None:
        if not api.point(NOTES).handlers():
            raise api.EchoError(f"semver needs a bump: pass --bump {'|'.join(BUMPS)}, or a unit contributes "
                                f"{NOTES} (what waits for the next version)")
        bump = auto_bump(notes(api, ref))
        if bump is None:
            raise NothingToRelease(f"nothing to release: {NOTES} names nothing at {ref}")
    return next_after(s, tagged(api, s, ref), bump, today)


def _made_refs(api, key: str) -> dict[str, str]:
    """The refs that say what `key` made: ref -> the tag's object."""
    if not KEY.match(key):
        raise api.EchoError(f"a key is letters, digits, - and _, not {key!r}")
    out = api.git("for-each-ref", "--format=%(refname) %(objectname)", f"{MADE}/{key}/")
    return dict(line.split() for line in out.splitlines())


def made(api, key: str) -> tuple[str, str, str] | None:
    """The version `make` tagged for `key`: (version, the commit tagged, the object the tag held: a signed tag's own,
    else the commit). It says what was made, not that the tag is still there; the object is kept as long as this."""
    for ref, held in _made_refs(api, key).items():
        return ref.rsplit("/", 1)[1][1:], api.git("rev-parse", f"{held}^{{commit}}"), held
    return None


def _update_refs(api, lines: list[str]) -> None:
    """The ref changes in one transaction: all or none."""
    r = subprocess.run(["git", "-C", str(api.project.root), "update-ref", "--stdin"], capture_output=True,
                       input="".join(f"{line}\n" for line in lines).encode())  # bytes: text gets \r\n on Windows
    if r.returncode != 0:
        raise api.EchoError(f"git update-ref: {r.stderr.decode('utf-8', 'replace').strip()}")


def forget(api, key: str) -> None:
    """What `key` made is not asked for any more."""
    _update_refs(api, [f"delete {ref}" for ref in _made_refs(api, key)])


def _signed(api, tag: str, commit: str) -> str:
    """The signed tag's object in the project's objects, no ref yet: `git tag -s` with the project's signer in an empty
    repository beside it (git makes a tag's object only together with its ref)."""
    root = api.project.root
    objects = api.git("rev-parse", "--path-format=absolute", "--git-path", "objects")
    # what the project's folder answers: the empty repository misses its config and its `includeIf gitdir:`
    config = [e.partition("\n") for e in
              api.git("config", "-z", "--get-regexp", r"^(user|author|committer|gpg|tag)\.").split("\0") if e]
    with tempfile.TemporaryDirectory(prefix="echo-tag-") as tmp:
        subprocess.run(["git", "init", "-q", "--bare", "--object-format", api.git("rev-parse", "--show-object-format"),
                        tmp], check=True, capture_output=True)
        env = {**os.environ, "GIT_DIR": tmp, "GIT_OBJECT_DIRECTORY": objects, "GIT_CONFIG_COUNT": str(len(config))}
        for i, (name, _, value) in enumerate(config):
            env |= {f"GIT_CONFIG_KEY_{i}": name, f"GIT_CONFIG_VALUE_{i}": value}
        r = subprocess.run(["git", "tag", "-s", "-m", tag, tag, commit], cwd=root, env=env, capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            raise api.EchoError(f"{tag} cannot be signed (git's tag.gpgSign is on): {r.stderr.strip()}")
        return subprocess.run(["git", "rev-parse", f"refs/tags/{tag}"], cwd=root, env=env, capture_output=True,
                              text=True, check=True).stdout.strip()


def _tag(api, tag: str, commit: str, key: str | None) -> None:
    """The new tag (signed when git's tag.gpgSign says so), in one transaction with what says that `key` made it (in
    place of what it made before)."""
    sign = api.git("config", "--type=bool", "--get", "tag.gpgSign", check=False) == "true"
    held = _signed(api, tag, commit) if sign else commit
    lines = [f"create refs/tags/{tag} {held}"]
    if key is not None:
        mine = f"{MADE}/{key}/{tag}"
        lines += [f"update {mine} {held}", *(f"delete {ref}" for ref in _made_refs(api, key) if ref != mine)]
    _update_refs(api, lines)


def push(root, refspecs: list[str], *flags: str, env: dict | None = None) -> tuple[subprocess.CompletedProcess, int]:
    """Pushes the refspecs to origin and nothing else (git's push.followTags would send the tag along with the branch),
    all or none. An origin that cannot do that gets them one after another, up to the first it refuses. -> (the
    result, how many of them origin has taken)."""
    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(root), "push", "--no-follow-tags", *flags, *args],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env={**(os.environ if env is None else env), "LANGUAGE": "C"})  # git's words are read
    if len(refspecs) > 1:
        r = run("--atomic", "origin", *refspecs)
        if r.returncode == 0:
            return r, len(refspecs)
        if "does not support --atomic push" not in r.stderr:
            return r, 0
    for done, refspec in enumerate(refspecs):
        r = run("origin", refspec)
        if r.returncode != 0:
            return r, done
    return r, len(refspecs)


def _untracked(api) -> set[str]:
    """Untracked files, and folders whose whole content is untracked (`dir/`): a new folder is cleaned whole, so no
    empty folder stays behind."""
    files = api.git("ls-files", "--others", "--exclude-standard").splitlines()
    dirs = api.git("ls-files", "--others", "--exclude-standard", "--directory", "--no-empty-directory").splitlines()
    return set(files) | set(dirs)


def _new_untracked(api, before: set[str]) -> list[str]:
    new = _untracked(api) - before
    dirs = [d for d in new if d.endswith("/")]
    return sorted(p for p in new if not any(p != d and p.startswith(d) for d in dirs))


def _undo(api, base: str, before: set[str]) -> str:
    """What the new-version handlers left behind, and the exact commands that drop it."""
    moved = api.git("rev-parse", "HEAD") != base
    dirty = bool(api.git("status", "--porcelain", "--untracked-files=no"))
    new = _new_untracked(api, before)
    if not (moved or dirty or new):
        return "Nothing is tagged or pushed; the tree is as it was."
    steps = [f"git reset --hard {base}"] if moved or dirty else []
    steps += [f"git clean -fd -- {shlex.join(new)}"] if new else []
    left = ", ".join(x for x, on in (("commits on top of the base", moved), ("uncommitted changes", dirty),
                                     (f"{len(new)} new file(s) or folder(s)", new)) if on)
    return f"Nothing is tagged or pushed. The handlers left {left}; to drop them: `{' && '.join(steps)}`"


def _publish(version: str, commit: str) -> str:
    return f"`{CLIENT} versions publish {version} {commit}`"


def _publish_hint(staging: str, tag: str, version: str, commit: str) -> str:
    return f"push by hand: `git push origin {staging} refs/tags/{tag}`, then publish: {_publish(version, commit)}"


def _push_failed(r: subprocess.CompletedProcess, staging: str, tag: str, version: str, base: str, commit: str,
                 staging_pushed: bool) -> str:
    said = "\n".join(x for x in (r.stdout.strip(), r.stderr.strip()) if x)
    head = f"{tag} is tagged at {commit[:12]} but the push failed:\n{said}\n"
    if staging_pushed:  # the version's commit is on origin: nothing to drop, only the tag is left
        return (head + f"If origin accepts the push of the tag (origin/{staging} has the version's commit already), "
                f"push by hand: `git push origin refs/tags/{tag}`, then publish: {_publish(version, commit)}")
    # `--porcelain`: a refused ref is `!\t<src>:<dst>\t[rejected] (<reason>)`; non-fast-forward or fetch first
    # means origin's staging moved since the fetch (another clone pushed): this commit can never go there. "atomic push
    # failed" there: the tag was the one refused
    if any(line.startswith("!") and f":refs/heads/{staging}\t[rejected]" in line and "atomic push failed" not in line
           for line in r.stdout.splitlines()):
        return (head + f"origin/{staging} moved since the fetch (another clone pushed), so this version cannot be "
                f"pushed. Drop it and make it again on the new {staging}: `git tag -d {tag} && git reset --hard {base} "
                f"&& git pull --ff-only origin {staging}`, then `{CLIENT} versions make` again")
    return (head + "If origin accepts the push (a network or account error, fixed now): "
            + _publish_hint(staging, tag, version, commit)
            + f". If origin refuses it, drop the version: `git tag -d {tag} && git reset --hard {base}`")


def _failed(api, e: Exception) -> list[str]:
    """A point's refusals (every `(id, reason)`) or a handler's failure, one line each."""
    reasons = getattr(e, "reasons", None)
    if reasons is not None:
        return [f"{cid}: {reason}" for cid, reason in reasons]
    return [str(e) if isinstance(e, api.EchoError) else f"{type(e).__name__}: {e}"]


def publish(api, version: str, commit: str, made: str = "") -> None:
    """Calls `versions:published`; a failure says how to run it again. `made`: what is done already, said first."""
    try:
        api.point(PUBLISHED).call({"version": version, "commit": commit})
    except Exception as e:  # what failed is said with the way to run it again
        said = "\n".join(_failed(api, e))
        raise api.EchoError(f"{made or f'v{version} at {commit[:12]}'}; {PUBLISHED} failed:\n{said}\n"
                            f"run it again when fixed: {_publish(version, commit)}") from None


def make(api, bump: str | None = None, today: date | None = None, key: str | None = None) -> tuple[str, str]:
    """Makes the next version on the staging branch; returns (version, the tagged commit). `key`: the caller's, `made`
    answers with this version from the tag on, whatever fails after it.

    1. Refuses off the staging branch, with uncommitted changes, when HEAD already has a version, and (with an
       origin) when the staging branch is behind origin's after `git fetch --tags`: nothing is touched.
    2. Asks `versions:new-version` {version, base}: its handlers prepare the version and may commit on top, and must
       commit what they write. A refusal or a failure, or uncommitted changes or new files left: nothing is tagged,
       the message gives the commands that drop what they left.
    3. Tags the resulting HEAD `v<version>` and pushes the staging branch and the tag to origin, both or none (where
       origin can do that, else the branch first). A failed push says how to push and publish by hand; refused as
       non-fast-forward (origin moved since the fetch), how to drop the version and make it again.
    4. Calls `versions:published` {version, commit}."""
    if key is not None:
        _made_refs(api, key)  # a bad key is refused before anything is done
    staging, branch = branches.role(api, "staging"), api.git("branch", "--show-current")
    if branch != staging:
        raise api.EchoError(f"a version is made on the staging branch {staging!r} (pr setting staging), not on "
                            f"{branch or 'a detached HEAD'!r}")
    if api.git("status", "--porcelain", "--untracked-files=no"):
        raise api.EchoError("uncommitted changes")
    origin = branches.has_origin(api)
    if origin:
        # origin without the staging branch yet: nothing to be behind, the push creates it
        on_origin = api.git("ls-remote", "--heads", "origin", f"refs/heads/{staging}")
        api.git("fetch", "-q", "--tags", "origin", *([staging] if on_origin else []))
        behind = api.git("rev-list", "--count", f"HEAD..refs/remotes/origin/{staging}") if on_origin else "0"
        if int(behind):
            raise api.EchoError(f"{staging} is {behind} commit(s) behind origin/{staging}: "
                                f"`git pull --ff-only origin {staging}` first; nothing was done")
    s = scheme(api)
    base = api.git("rev-parse", "HEAD")
    done = [t for t in api.git("tag", "--points-at", base).split() if t.startswith("v") and SCHEMES[s].match(t[1:])]
    if done:
        pushed = origin and api.git("ls-remote", "--tags", "origin", f"refs/tags/{done[0]}")
        hint = "" if pushed or not origin else " and is not on origin: " + _publish_hint(staging, done[0], done[0][1:],
                                                                                          base)
        raise api.EchoError(f"HEAD is already {done[0]}{hint}")
    version = next_version(api, bump, today=today)
    tag = f"v{version}"
    if api.git("tag", "--list", tag):
        raise api.EchoError(f"tag {tag} already exists but is not reachable from HEAD (a side branch?): "
                            f"`git tag -d {tag}` if it is a leftover")
    before = _untracked(api)
    try:
        api.point(NEW_VERSION).veto({"version": version, "base": base})
    except Exception as e:  # a refusal or a failure: nothing is tagged, the way back is said
        raise api.EchoError(f"{tag}: {NEW_VERSION} stopped it:\n" + "\n".join(_failed(api, e))
                            + f"\n{_undo(api, base, before)}") from None
    if api.git("status", "--porcelain", "--untracked-files=no") or _new_untracked(api, before):
        # a file written and not committed would be missing from the tagged commit
        raise api.EchoError(f"{tag}: the {NEW_VERSION} handlers left uncommitted changes or new files; nothing is "
                            f"tagged, commit them in the handler\n{_undo(api, base, before)}")
    commit = api.git("rev-parse", "HEAD")
    try:
        _tag(api, tag, commit, key)
    except api.EchoError as e:
        raise api.EchoError(f"{e}\n{_undo(api, base, before)}") from None
    if origin:
        r, pushed = push(api.project.root, [staging, f"refs/tags/{tag}"], "--porcelain")
        if r.returncode != 0:
            raise api.EchoError(_push_failed(r, staging, tag, version, base, commit, pushed > 0))
    publish(api, version, commit, f"{tag} is made at {commit[:12]}" + (" and pushed" if origin else ""))
    return version, commit
