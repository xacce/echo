"""echo's own release (spec/build.md, Release): `echo release` in the echo repo builds the committed tree once, checks
it against the last release and on a clean project, signs a manifest of its artifacts, tags `v<version>` and puts
the assets on a GitHub Release through `gh`. No GitHub Actions; only a person at a terminal releases.

A release that stopped half way is finished by running `echo release` again on the same commit: the tag, the push and
the GitHub Release are each made only when they are missing.
"""
import io
import json
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path

from . import build, schema, sets, trees
from .errors import EchoError
from .host import gh_command, git, terminal_confirm

NOTHING = 3  # exit code: nothing to release
BUMPS = ("patch", "minor", "major")
TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
SIGNERS = Path("core") / "src" / "allowed_signers.txt"  # in the tree released: the keys its releases are signed with
GET_ECHO = Path("core") / "src" / "get_echo.py"
USAGE = "usage: release [--version X.Y.Z]"


# assets -------------------------------------------------------------------------------------------------------------

def pack(artifact: Path) -> bytes:
    """An artifact directory as a zip with fixed timestamps: the same artifact gives the same bytes."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(q for q in artifact.rglob("*") if q.is_file()):
            info = zipfile.ZipInfo(p.relative_to(artifact).as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            zf.writestr(info, p.read_bytes(), zipfile.ZIP_DEFLATED)
    return out.getvalue()


def assets(version: str, commit: str, members: list, root: Path, out: Path) -> Path:
    """Write every member's artifact (built under the store layout `root`) as `<unit>-<hash12>.zip` and the
    manifest into `out`; returns the manifest's path."""
    out.mkdir(parents=True, exist_ok=True)
    doc = {"release": version, "commit": commit, "core": None, "units": {}}
    for u in members:
        data = pack(build.artifact_dir(root, u, u.hash))
        name = f"{u.name}-{u.hash[:12]}.zip"
        (out / name).write_bytes(data)
        entry = {"api": u.contract, "hash": u.hash, "asset": name, "sha256": build.sha(data)}
        if u.name == "core":
            doc["core"] = entry
        elif u.name != "local":
            doc["units"][u.name] = entry
    errs = schema.errors(doc, schema.load_spec("manifest"))
    if errs:
        raise EchoError("release manifest is not valid:\n  " + "\n  ".join(errs))
    path = out / "manifest.json"
    path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return path


def sign(manifest: Path, key: Path) -> Path:
    """`manifest.json.sig` beside it, by the release key (ssh-keygen -Y sign, namespace echo-release)."""
    r = subprocess.run(["ssh-keygen", "-Y", "sign", "-q", "-f", str(key), "-n", "echo-release", str(manifest)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise EchoError(f"signing {manifest}: {r.stderr.strip()}")
    return manifest.with_name(manifest.name + ".sig")


def verify(data: bytes, sig: bytes, signers: Path) -> None:
    """A manifest's signature checked against the keys in `signers` (allowed_signers, principal echo-release)."""
    with tempfile.TemporaryDirectory() as tmp:
        s = Path(tmp) / "manifest.json.sig"
        s.write_bytes(sig)
        keys = Path(tmp) / "allowed_signers"  # as text: a checkout's line ends do not matter
        keys.write_text("".join(x + "\n" for x in signers.read_text(encoding="utf-8").splitlines()), encoding="utf-8",
                        newline="\n")
        r = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", str(keys), "-I", "echo-release", "-n",
                            "echo-release", "-s", str(s)], input=data, capture_output=True)
    if r.returncode != 0:
        raise EchoError(f"release manifest signature does not verify: {r.stderr.decode(errors='replace').strip()}")


def get_echo(tree: Path, version: str, core_entry: dict, releases: str) -> str:
    """The bootstrap of this release: the tree's get_echo.py with the release's values written in."""
    text = (tree / GET_ECHO).read_text(encoding="utf-8")
    signers = (tree / SIGNERS).read_text(encoding="utf-8")
    value = json.dumps({"version": version, "releases": releases, "asset": core_entry["asset"],
                        "sha256": core_entry["sha256"], "signers": signers}, indent=1, sort_keys=True)
    if "\nRELEASE = None\n" not in text:
        raise EchoError(f"{GET_ECHO}: no `RELEASE = None` line to write the release into")
    return text.replace("\nRELEASE = None\n", f"\nRELEASE = {value}\n", 1)


# versions and notes -------------------------------------------------------------------------------------------------

def parse(tag: str) -> tuple[int, int, int]:
    m = TAG.match(tag)
    if not m:
        raise EchoError(f"{tag}: not a release tag v<major>.<minor>.<patch>")
    return tuple(int(x) for x in m.groups())


def bumped(version: tuple[int, int, int], bump: str) -> str:
    major, minor, patch = version
    return {"major": f"{major + 1}.0.0", "minor": f"{major}.{minor + 1}.0", "patch": f"{major}.{minor}.{patch + 1}"}[bump]


def release_tags(root: Path, rev: str = "HEAD") -> list[str]:
    """The release tags `rev` holds, oldest version first."""
    return sorted((t for t in git(root, "tag", "--merged", rev, "--list", "v*").split() if TAG.match(t)), key=parse)


def note(path: Path) -> tuple[str, str]:
    """(bump, text) of a changes/ note: first line `bump: major|minor|patch`, then the text."""
    first, _, text = path.read_text(encoding="utf-8-sig").partition("\n")
    key, _, bump = first.partition(":")
    if key.strip() != "bump" or bump.strip() not in BUMPS:
        raise EchoError(f"{path}: the first line is `bump: major|minor|patch`")
    return bump.strip(), text.strip()


def notes_since(root: Path, prev: str | None, tree: Path, found: dict) -> dict[str, list[tuple[str, str]]]:
    """unit -> [(bump, text)] of the changes/ notes added or changed since the release `prev` (all of them when there
    is none), read from the tree released."""
    dirs = {u.path.relative_to(tree).as_posix(): n for n, u in found.items()}
    if prev is None:
        paths = [p.relative_to(tree).as_posix() for u in found.values() for p in sorted((u.path / "changes").glob("*.md"))]
    else:
        paths = git(root, "diff", "--name-only", "--diff-filter=AMR", prev, "HEAD").splitlines()
    out: dict[str, list[tuple[str, str]]] = {}
    for rel in paths:
        head, _, name = rel.rpartition("/changes/")
        if head in dirs and "/" not in name and name.endswith(".md"):
            out.setdefault(dirs[head], []).append(note(tree / rel))
    return out


def body(version: str, notes: dict, order: list[str]) -> str:
    parts = [f"echo {version}. A new machine: `python get-echo.py` (an asset of this release). A project: "
             f"`echo-install use {version}`."]
    for n in order:
        for _, text in notes.get(n, []):
            parts.append(f"## {n}\n\n{text or '-'}")
    return "\n\n".join(parts) + "\n"


# what changed -------------------------------------------------------------------------------------------------------

def built(root: Path, rev: str, tmp: Path, name: str) -> tuple[Path, dict] | None:
    """The tree of commit `rev`, every unit of it built into `tmp/<name>/build`: (tree, units); None for a tree
    without units (an echo 1 release)."""
    tree = trees.archive(root, rev, tmp / name / "tree")
    if not (tree / "core" / "unit.json").is_file():
        return None
    found = trees.discover(tree)
    trees.build_units(found, found, tmp / name / "build", f"git:{rev}")
    return tree, found


def changes(prev: dict | None, found: dict, notes: dict, prev_tag: str | None) -> list[str]:
    """The units changed since the last release; refuses a change with no note and a contract change without a
    bigger `api`."""
    if prev is None:  # the first release of echo 2: every unit is new, its notes are optional
        return sorted(found)
    since = f"since {prev_tag}"
    changed = sorted(n for n in found if n not in prev or prev[n].hash != found[n].hash)
    removed = sorted(n for n in prev if n not in found)
    problems = [f"{n} changed {since} without a note in its changes/" for n in changed if n not in notes]
    if removed and not notes:
        problems.append(f"{', '.join(removed)} removed {since}: say so in a changes/ note")
    for n in changed:
        if n not in prev:
            continue
        old, new = prev[n], found[n]
        if new.contract < old.contract:
            problems.append(f"{n}: api {new.contract} is below {old.contract} of {prev_tag}")
        elif build.contract(new) != build.contract(old) and new.contract == old.contract:
            problems.append(f"{n}: its exports, points, commands, settings or stores changed {since}: "
                            f"raise its api above {old.contract}")
    if problems:
        raise EchoError("not releasable:\n  " + "\n  ".join(problems))
    return changed + [f"{n} (removed)" for n in removed]


# the release --------------------------------------------------------------------------------------------------------

class Gh:
    def __init__(self, root: Path):
        self.root = root

    def __call__(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([*gh_command(), *args], cwd=self.root, capture_output=True, text=True,
                              encoding="utf-8")

    def published(self, tag: str) -> set[str] | None:
        """The asset names of the GitHub Release `tag`; None when there is none."""
        r = self("release", "view", tag, "--json", "assets")
        if r.returncode != 0:
            return None
        return {a["name"] for a in json.loads(r.stdout or "{}").get("assets", [])}


def make(rt, argv: list[str], confirm=terminal_confirm) -> int:
    from .api import Api
    from .testkit import Project
    args = list(argv)
    wanted = None
    if args[:1] == ["--version"] and len(args) == 2:
        wanted = args[1]
        parse("v" + wanted)
    elif args:
        raise EchoError(USAGE)
    root = rt.root
    if not (root / "core" / "unit.json").is_file():
        raise EchoError(f"{root}: echo release runs in the echo repo (core/, bundles/)")
    if git(root, "status", "--porcelain", "--untracked-files=no"):
        raise EchoError("uncommitted changes: a release is made of a commit")
    if "origin" not in git(root, "remote").split():
        raise EchoError("no origin to publish to")
    commit = git(root, "rev-parse", "HEAD")
    branch = git(root, "branch", "--show-current")
    key = Api(rt, "core").settings["release_key"]
    if not key or not Path(key).is_file():
        raise EchoError(f"no release key: set core's release_key in {rt.home / 'settings.json'} "
                        "({\"core\": {\"release_key\": \"<path of the private key>\"}})")
    at_head = sorted((t for t in git(root, "tag", "--points-at", "HEAD", "--list", "v*").split() if TAG.match(t)),
                     key=parse)
    tags = release_tags(root)
    if at_head:
        tag = at_head[-1]
        if wanted and f"v{wanted}" != tag:
            raise EchoError(f"HEAD is released as {tag} already")
        older = [t for t in tags if parse(t) < parse(tag)]
        prev_tag = older[-1] if older else None
    else:
        prev_tag = tags[-1] if tags else None
        tag = None
    gh = Gh(root)
    with tempfile.TemporaryDirectory(prefix="echo-release-") as tmp_:
        tmp = Path(tmp_)
        tree, found = built(root, commit, tmp, "head") or (None, None)
        if found is None or "core" not in found:
            raise EchoError(f"{commit[:12]}: no core/ in the commit")
        prev = built(root, prev_tag, tmp, "prev") if prev_tag else None
        notes = notes_since(root, prev_tag if prev else None, tree, found)
        changed = changes(prev[1] if prev else None, found, notes, prev_tag)
        if tag is None:
            if not changed:
                print(f"release: nothing to release: the units are those of {prev_tag}")
                return NOTHING
            base = parse(prev_tag) if prev_tag else (0, 0, 0)
            bumps = [b for items in notes.values() for b, _ in items]
            if not wanted and not bumps:
                raise EchoError("no changes/ note says how big the release is: add one, or give --version")
            version = wanted or bumped(base, max(bumps, key=BUMPS.index))
            if parse("v" + version) <= base:
                raise EchoError(f"{version} is not above {prev_tag}")
            tag = f"v{version}"
        version = tag[1:]
        published = gh.published(tag)
        members = [found[n] for n in sets.closure(found, list(found))]
        sets.check(members)
        for u in members:
            u.origin = f"release:{version}"
        out = tmp / "assets"
        manifest = assets(version, commit, members, tmp / "head" / "build", out)
        names = {p.name for p in out.iterdir()} | {"manifest.json.sig", "get-echo.py"}
        if published is not None and names <= published:
            print(f"release: {tag} is published already")
            return NOTHING
        Api(rt, "core").point("core:release").veto({"version": version, "commit": commit, "branch": branch})
        consumer = Project(under=(sets.document(members), tmp / "head" / "build"))
        try:
            r = consumer.run("check")
        finally:
            consumer.close()
        if r.returncode != 0:
            raise EchoError(f"check of the release's units on a clean project failed:\n{(r.stderr or r.stdout).strip()}")
        sig = sign(manifest, Path(key))
        verify(manifest.read_bytes(), sig.read_bytes(), tree / SIGNERS)
        core_entry = json.loads(manifest.read_text(encoding="utf-8"))["core"]
        (out / "get-echo.py").write_text(get_echo(tree, version, core_entry, _releases_url(root)), encoding="utf-8",
                                         newline="\n")
        notes_file = tmp / "notes.md"
        notes_file.write_text(body(version, notes, [u.name for u in members]), encoding="utf-8", newline="\n")
        tagged = bool(at_head)
        on_origin = bool(git(root, "ls-remote", "--tags", "origin", f"refs/tags/{tag}"))
        if not confirm([f"release echo {version} at {commit[:12]} ({branch or 'detached'}):",
                        *(f"  {c}" for c in changed or ["(the tagged commit, again)"]),
                        f"  tag {tag}" + (" (there already)" if tagged else ""),
                        f"  push {tag} to origin" + (" (there already)" if on_origin else ""),
                        f"  GitHub Release {tag} with {len(names)} assets through gh"
                        + (" (exists: its missing assets)" if published is not None else "")]):
            raise EchoError("nothing was done")
        if not tagged:
            git(root, "tag", tag, commit)
        if not on_origin:
            r = subprocess.run(["git", "-C", str(root), "push", "-q", "origin", f"refs/tags/{tag}"], capture_output=True,
                               text=True, encoding="utf-8")
            if r.returncode != 0:
                raise EchoError(f"{tag} is tagged at {commit[:12]} but the push failed: {(r.stderr or r.stdout).strip()}"
                                f"\n  fix it, then `echo release` again pushes and publishes it")
        files = [str(out / n) for n in sorted(names)]
        if published is None:
            r = gh("release", "create", tag, "--verify-tag", "--title", tag, "--notes-file", str(notes_file), *files)
        else:
            r = gh("release", "upload", tag, "--clobber", *files)
        if r.returncode != 0:
            raise EchoError(f"{tag} is tagged at {commit[:12]} and pushed, the GitHub Release failed: "
                            f"{(r.stderr or r.stdout).strip()}\n  `echo release` again publishes it")
    print(f"release: echo {version} is published: {r.stdout.strip()}")
    return 0


def _releases_url(root: Path) -> str:
    """Where the release's assets are downloaded from: origin's GitHub releases."""
    url = git(root, "remote", "get-url", "origin")
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", url)
    if not m:
        from .install import RELEASES
        return RELEASES
    return f"https://github.com/{m.group(1)}/releases/download"
