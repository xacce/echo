"""echo's own release (spec/build.md, Release). The version and its tag are made by `versions make` on the staging
branch like any project's (the echo repo's local unit feeds versions:notes from the units' changes/ notes and asks
`release check` in versions:new-version). The echo repo's local unit also contributes `versions:published`: it runs
the tree's internal `echo.publish` entry point (`client.py --from TREE --publish VERSION COMMIT`), consenting to
exactly that version and commit, so a release task publishes without a second `yes`. `echo release [VERSION]` by
hand publishes that tag behind the owner's gate: builds its commit once, checks it against the last release and on a
clean project, signs a manifest of its artifacts and puts them on a GitHub Release through `gh`. No GitHub Actions.

A publication that stopped half way is finished by `echo release VERSION` (or `versions publish VERSION COMMIT`)
again: the push of the tag and the GitHub Release are each made only when missing, only missing or failed placeholder
assets are uploaded (missing without `--clobber`, placeholders replaced separately with `--clobber`), and a draft is
published once complete. Repairs of one tag are serialized; retained assets are verified against the signed manifest
before anything changes, and a mismatch stops. Every `gh` release call names the repository derived from origin as
`--repo`, so `GH_REPO` cannot redirect it. A tag on origin at another commit is refused before anything is published.
"""
import io
import json
import os
import re
import subprocess
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

from . import build, schema, sets, stores, trees
from .errors import EchoError
from .host import gh_command, git, owner_confirm

NOTHING = 3  # exit code: nothing to release
BUMPS = ("patch", "minor", "major")
TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
SIGNERS = Path("core") / "src" / "allowed_signers.txt"  # in the tree released: the keys its releases are signed with
GET_ECHO = Path("core") / "src" / "get_echo.py"
USAGE = "usage: release [VERSION] | release check [REV] [--since BASE]"


# assets -------------------------------------------------------------------------------------------------------------

def pack(artifact: Path) -> bytes:
    """An artifact directory as a zip with fixed timestamps and Unix metadata, entries in POSIX path order: the
    same artifact gives the same bytes on every platform."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        files = sorted((q for q in artifact.rglob("*") if q.is_file()),
                       key=lambda q: q.relative_to(artifact).as_posix())
        for p in files:
            info = zipfile.ZipInfo(p.relative_to(artifact).as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3  # Unix, never the host's platform metadata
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


def note(text: str, where: str) -> tuple[str, str]:
    """(bump, text) of a changes/ note: first line `bump: major|minor|patch`, then the text."""
    first, _, rest = text.lstrip("\ufeff").partition("\n")
    key, _, bump = first.partition(":")
    if key.strip() != "bump" or bump.strip() not in BUMPS:
        raise EchoError(f"{where}: the first line is `bump: major|minor|patch`")
    return bump.strip(), rest.strip()


def unit_dirs(root: Path, ref: str) -> dict[str, str]:
    """{unit dir: unit name} of commit `ref` (the layout trees.discover reads: core/, bundles/<b>/)."""
    out = {}
    for path in git(root, "ls-tree", "-r", "--name-only", ref, "--", "core/unit.json", "bundles").splitlines():
        head, _, name = path.rpartition("/")
        if name == "unit.json" and (head == "core" or (head.startswith("bundles/") and head.count("/") == 1)):
            out[head] = json.loads(git(root, "show", f"{ref}:{path}"))["name"]
    return out


def last_release(root: Path, ref: str, below: str | None = None) -> str | None:
    """The newest release tag `ref` holds (below the tag `below` when given)."""
    tags = [t for t in release_tags(root, ref) if below is None or parse(t) < parse(below)]
    return tags[-1] if tags else None


def notes(root: Path, ref: str, prev: str | None) -> list[dict]:
    """The changes/ notes of commit `ref` added or changed since the release `prev` (None: every note):
    [{unit, path, bump, text}], by path. Git only, nothing is built."""
    dirs = unit_dirs(root, ref)
    if prev is None:
        paths = git(root, "ls-tree", "-r", "--name-only", ref, "--", *dirs).splitlines()
    else:
        paths = git(root, "diff", "--name-only", "--diff-filter=AMR", prev, ref, "--", *dirs).splitlines()
    out = []
    for rel in sorted(paths):
        head, _, name = rel.rpartition("/changes/")
        if head in dirs and "/" not in name and name.endswith(".md"):
            bump, text = note(git(root, "show", f"{ref}:{rel}"), rel)
            out.append({"unit": dirs[head], "path": rel, "bump": bump, "text": text})
    return out


def body(version: str, found: list[dict], order: list[str]) -> str:
    parts = [f"echo {version}. A new machine: `python get-echo.py` (an asset of this release). A project: "
             f"`echo-install use {version}`."]
    for n in order:
        for x in found:
            if x["unit"] == n:
                parts.append(f"## {n}\n\n{x['text'] or '-'}")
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

def github_repo(root: Path) -> str | None:
    """The `owner/name` of origin when origin is a GitHub URL, else None."""
    url = git(root, "remote", "get-url", "origin")
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", url)
    return m.group(1) if m else None


class Gh:
    def __init__(self, root: Path):
        self.root = root
        self.repo = github_repo(root)

    def __call__(self, *args: str) -> subprocess.CompletedProcess:
        if self.repo and args[:1] == ("release",) and len(args) >= 3:
            args = (*args[:3], "--repo", self.repo, *args[3:])
        env = {k: v for k, v in os.environ.items() if k not in ("GH_REPO", "GITHUB_REPOSITORY")}
        return subprocess.run([*gh_command(), *args], cwd=self.root, capture_output=True, text=True,
                              encoding="utf-8", env=env)

    def published(self, tag: str) -> tuple[bool, dict[str, dict]] | None:
        """(is draft, {asset name: asset}) of the GitHub Release `tag`; None when it is confirmed missing, an
        EchoError for any other lookup failure."""
        r = self("release", "view", tag, "--json", "assets,isDraft")
        if r.returncode != 0:
            said = "\n".join(x for x in (r.stdout.strip(), r.stderr.strip()) if x)
            if said.strip().lower() == "release not found":
                return None
            raise EchoError(f"cannot read GitHub Release {tag}: {said or f'exit code {r.returncode}'}")
        try:
            doc = json.loads(r.stdout or "{}")
        except ValueError as e:
            raise EchoError(f"cannot read GitHub Release {tag}: {e}: {(r.stdout or r.stderr).strip()}")
        return bool(doc.get("isDraft")), {a["name"]: a for a in doc.get("assets", []) if isinstance(a, dict) and "name" in a}

    def download(self, tag: str, names: list[str], dest: Path) -> None:
        """Download the named assets of `tag` into `dest`."""
        dest.mkdir(parents=True, exist_ok=True)
        args = ["release", "download", tag, "--dir", str(dest), "--clobber"]
        for name in names:
            args += ["--pattern", name]
        r = self(*args)
        if r.returncode != 0:
            raise EchoError(f"cannot download retained assets of {tag}: {(r.stderr or r.stdout).strip()}")


def complete_asset(asset: dict) -> bool:
    """An asset that finished uploading: not a starter placeholder and not empty."""
    if asset.get("state") is not None and asset.get("state") != "uploaded":
        return False
    size = asset.get("size")
    return size is None or int(size) > 0


def asset_digest(asset: dict) -> str | None:
    digest = asset.get("digest")
    if isinstance(digest, str) and digest.lower().startswith("sha256:"):
        return digest.split(":", 1)[1].strip().lower()
    return None


@contextmanager
def tag_lock(root: Path, tag: str):
    """Serialize repairs of the same release tag across processes (a file lock outside the worktree)."""
    common = Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    release_dir = common / "echo" / "locks" / "release"
    store = stores.Store("core", "release", {}, release_dir, release_dir / "release.lock")
    with store.lock(key=tag):
        yield


def verify_retained(gh: Gh, tag: str, retained: dict[str, dict], out: Path, tmp: Path, manifest: Path, sig: Path,
                    tree: Path) -> None:
    """Verify every asset kept on GitHub against the signed manifest/local release before publishing: downloaded
    bytes or their sha256 digest must match; a mismatch stops the publication."""
    if not retained:
        return
    local = {n: (out / n).read_bytes() for n in retained}
    fetched = tmp / "retained"
    need = []
    for name in sorted(retained):
        want = build.sha(local[name])
        got = asset_digest(retained[name])
        if got is None:
            need.append(name)
        elif name == "manifest.json.sig":
            if got != want:
                need.append(name)  # verify its signature over the manifest below
        elif got != want:
            raise EchoError(f"retained asset {name} of {tag} does not match the release: sha256 {got[:12]}, "
                            f"expected {want[:12]}")
    if need:
        gh.download(tag, need, fetched)
    for name in need:
        data = (fetched / name).read_bytes()
        if name == "manifest.json.sig":
            verify(local["manifest.json"], data, tree / SIGNERS)
        elif build.sha(data) != build.sha(local[name]):
            raise EchoError(f"retained asset {name} of {tag} does not match the release: "
                            f"sha256 {build.sha(data)[:12]}, expected {build.sha(local[name])[:12]}")
    doc = json.loads(local["manifest.json"])
    for entry in [doc["core"], *doc["units"].values()]:
        data = (out / entry["asset"]).read_bytes()
        if build.sha(data) != entry["sha256"]:
            raise EchoError(f"release asset {entry['asset']} does not match its manifest checksum")


def remote_tag(root: Path, tag: str) -> tuple[bool, str]:
    """(origin has `tag`, the commit it resolves to there; an annotated tag is peeled to its commit)."""
    r = subprocess.run(["git", "-C", str(root), "ls-remote", "--tags", "origin", f"refs/tags/{tag}",
                        f"refs/tags/{tag}^{{}}"], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise EchoError(f"git ls-remote origin: {(r.stderr or r.stdout).strip()}")
    refs = {}
    for line in r.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        if sha and ref:
            refs[ref.strip()] = sha.strip()
    direct = refs.get(f"refs/tags/{tag}")
    if direct is None:
        return False, ""
    return True, refs.get(f"refs/tags/{tag}^{{}}", direct)


def _echo_repo(root: Path) -> None:
    if not (root / "core" / "unit.json").is_file():
        raise EchoError(f"{root}: echo release runs in the echo repo (core/, bundles/)")


def compared(root: Path, rev: str, tmp: Path, prev_ref: str | None, label: str | None) -> tuple[Path, dict, list, list]:
    """Commit `rev` against commit `prev_ref` (None: nothing before it, every unit new): (tree, units, the notes added
    since, the changed units). Refuses a tree without core/, a change with no note, a contract change without a bigger
    `api`; `label` names `prev_ref` in what it says."""
    tree, found = built(root, rev, tmp, "head") or (None, None)
    if found is None or "core" not in found:
        raise EchoError(f"{rev}: no core/ in the commit")
    prev = built(root, prev_ref, tmp, "prev") if prev_ref else None
    found_notes = notes(root, rev, prev_ref)
    by_unit: dict[str, list] = {}
    for x in found_notes:
        by_unit.setdefault(x["unit"], []).append(x)
    return tree, found, found_notes, changes(prev[1] if prev else None, found, by_unit, label)


def releasable(root: Path, rev: str, tmp: Path, below: str | None = None) -> tuple[Path, dict, str | None, list, list]:
    """Commit `rev` against the last release before it (below the tag `below`): (tree, units, the last release, its
    notes, the changed units). `compared`'s refusals, and no change at all."""
    prev_tag = last_release(root, rev, below)
    tree, found, found_notes, changed = compared(root, rev, tmp, prev_tag, prev_tag)
    if not changed:
        raise EchoError(f"nothing to release: the units are those of {prev_tag}")
    return tree, found, prev_tag, found_notes, changed


def checked(root: Path, rev: str = "HEAD", since: str | None = None) -> tuple[list[str], list[dict]]:
    """What `release check` reads: the changed units and the notes added or changed since the last release (with
    `since`: since its merge base with BASE). EchoError when REV may not be released."""
    _echo_repo(root)
    rev = git(root, "rev-parse", rev)
    with tempfile.TemporaryDirectory(prefix="echo-release-check-") as tmp:
        if since is None:
            _, _, _, found_notes, changed = releasable(root, rev, Path(tmp))
        else:
            _, _, found_notes, changed = compared(root, rev, Path(tmp), git(root, "merge-base", since, rev), since)
    return changed, found_notes


def check(root: Path, rev: str = "HEAD", since: str | None = None) -> list[str]:
    """`release check [REV] [--since BASE]`: may REV be the next release (versions:new-version of the echo repo asks
    it before the tag)? With `since`: does REV's change over its merge base with BASE hold together (a note for each
    changed unit, a bigger api for a changed contract; no change is fine), as a PR into BASE must. The changed units;
    EchoError when not."""
    return checked(root, rev, since)[0]


def _publish(rt, wanted: str | None, commit: str | None, agreed: bool, confirm=owner_confirm) -> int:
    """Publish the tag `v<wanted>` (None: the last release tag HEAD holds) at `commit` (None: the tag's commit).
    `agreed` is the tree-internal `versions:published` entry point's consent for exactly that version and commit;
    a manual `release` passes the owner's gate."""
    from .api import Api
    from .testkit import Project
    root = rt.root
    _echo_repo(root)
    if "origin" not in git(root, "remote").split():
        raise EchoError("no origin to publish to")
    key = Api(rt, "core").settings["release_key"]
    if not key or not Path(key).is_file():
        raise EchoError(f"no release key: set core's release_key in {rt.home / 'settings.json'} "
                        "({\"core\": {\"release_key\": \"<path of the private key>\"}})")
    tag = f"v{wanted.removeprefix('v')}" if wanted else last_release(root, "HEAD")
    if tag is None or not git(root, "tag", "--list", tag):
        raise EchoError(f"no version tag {tag or 'in HEAD'}: a version is made by `versions make` on the staging "
                        "branch (the release task of the flow)")
    parse(tag)
    version, actual = tag[1:], git(root, "rev-list", "-n", "1", tag)
    if commit is None:
        commit = actual
    elif commit != actual:
        raise EchoError(f"{tag} is at {actual[:12]}, not the consented commit {commit[:12]}: nothing was done")
    on_origin, remote_commit = remote_tag(root, tag)
    if on_origin and remote_commit != commit:
        raise EchoError(f"origin has {tag} at {remote_commit[:12]}, not {commit[:12]} (this clone's tag): "
                        "nothing was done")
    gh = Gh(root)
    with tag_lock(root, tag), tempfile.TemporaryDirectory(prefix="echo-release-") as tmp_:
        tmp = Path(tmp_)
        tree, found, prev_tag, found_notes, changed = releasable(root, commit, tmp, below=tag)
        state = gh.published(tag)
        existing = state is not None
        draft, published_assets = state if state is not None else (False, {})
        members = [found[n] for n in sets.closure(found, list(found))]
        sets.check(members)
        for u in members:
            u.origin = f"release:{version}"
        out = tmp / "assets"
        manifest = assets(version, commit, members, tmp / "head" / "build", out)
        names = {p.name for p in out.iterdir()} | {"manifest.json.sig", "get-echo.py"}
        if existing:
            complete = {n for n, a in published_assets.items() if complete_asset(a)}
            missing = names - set(published_assets)
            broken = {n for n in names if n in published_assets and n not in complete}
        else:
            missing, broken = set(names), set()
        upload = missing | broken
        retained = {n: published_assets[n] for n in names if existing and n not in upload}
        lines = [f"publish echo {version} ({tag} at {commit[:12]}, since {prev_tag or 'the start'}):",
                 *(f"  {c}" for c in changed),
                 f"  push {tag} to origin" + (" (there already)" if on_origin else ""),
                 f"  GitHub Release {tag} with {len(names)} assets through gh"
                 + (" (draft: publish after its missing assets)" if draft else
                    " (exists: its missing assets)" if existing else "")]
        if existing and not upload and not draft:
            if not agreed and not confirm(lines):
                raise EchoError("nothing was done")
            print(f"release: {tag} is published already")
            return 0 if agreed else NOTHING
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
        verify_retained(gh, tag, retained, out, tmp / "retained", manifest, sig, tree)
        notes_file = tmp / "notes.md"
        notes_file.write_text(body(version, found_notes, [u.name for u in members]), encoding="utf-8", newline="\n")
        if agreed and confirm is owner_confirm:
            print("\n".join(lines))
            print(f"publish of {tag}: the release task is the owner's consent, going on")
            go = True
        else:
            go = confirm(lines)
        if not go:
            raise EchoError("nothing was done")
        if not on_origin:
            r = subprocess.run(["git", "-C", str(root), "push", "-q", "origin", f"refs/tags/{tag}"], capture_output=True,
                               text=True, encoding="utf-8")
            if r.returncode != 0:
                raise EchoError(f"the push of {tag} failed: {(r.stderr or r.stdout).strip()}\n  fix it, then "
                                f"`versions publish {version} {commit}` or `echo release {version}` again")
        if not existing:
            files = [str(out / n) for n in sorted(names)]
            r = gh("release", "create", tag, "--verify-tag", "--title", tag, "--notes-file", str(notes_file), *files)
            if r.returncode != 0:
                raise EchoError(f"{tag} is on origin, the GitHub Release failed: {(r.stderr or r.stdout).strip()}\n"
                                f"  `versions publish {version} {commit}` or `echo release {version}` again publishes it")
        else:
            for group, clobber in ((missing, False), (broken, True)):
                if not group:
                    continue
                files = [str(out / n) for n in sorted(group)]
                r = gh("release", "upload", tag, *(["--clobber"] if clobber else []), *files)
                if r.returncode != 0:
                    raise EchoError(f"{tag} is on origin, the GitHub Release failed: {(r.stderr or r.stdout).strip()}\n"
                                    f"  `versions publish {version} {commit}` or `echo release {version}` again "
                                    "publishes it")
            if draft:
                r = gh("release", "edit", tag, "--draft=false")
                if r.returncode != 0:
                    raise EchoError(f"the draft GitHub Release {tag} was not published: "
                                    f"{(r.stderr or r.stdout).strip()}\n  `versions publish {version} {commit}` or "
                                    f"`echo release {version}` again publishes it")
    print(f"release: echo {version} is published: {r.stdout.strip()}")
    return 0


def publish(rt, version: str, commit: str) -> int:
    """The tree-internal publication entry point of the echo repo's `versions:published`: publish exactly VERSION
    tagged at COMMIT, refusing any other tag, commit or remote tag."""
    parse(f"v{version}")  # validate before doing anything: never dispatch `check` or another command
    return _publish(rt, version, commit, agreed=True)


def make(rt, argv: list[str], confirm=owner_confirm) -> int:
    """`release [VERSION]`: publish the version tag `vVERSION` (default: the last release tag HEAD holds), made by
    `versions make` on the staging branch: its artifacts, signed, on a GitHub Release. `release check [REV]`: may REV
    be released. Always behind the owner's gate; the release task's consent is the separate tree entry point
    `release.publish`, never a `release` subcommand."""
    root = rt.root
    args = list(argv)
    if args[:1] == ["check"]:
        rest, since = args[1:], None
        if "--since" in rest:
            i = rest.index("--since")
            since, rest = (rest[i + 1] if i + 1 < len(rest) else None), rest[:i] + rest[i + 2:]
            if since is None:
                raise EchoError(USAGE)
        if len(rest) > 1:
            raise EchoError(USAGE)
        changed, found_notes = checked(root, rest[0] if rest else "HEAD", since)
        print(f"release check: {'holds together' if since else 'releasable'}, changed: {', '.join(changed) or 'none'}")
        for n in found_notes:
            print(f"  note {n['path']}: {(n['text'].splitlines() or ['-'])[0]} ({n['bump']})")
        return 0
    if args[:1] == ["publish"]:
        confirm(["publishing one version is the release task's `versions:published` entry point, not `echo release`"])
        raise EchoError(USAGE)
    if len(args) > 1:
        raise EchoError(USAGE)
    return _publish(rt, args[0] if args else None, None, agreed=False, confirm=confirm)


def _releases_url(root: Path) -> str:
    """Where the release's assets are downloaded from: origin's GitHub releases."""
    repo = github_repo(root)
    if not repo:
        from .install import RELEASES
        return RELEASES
    return f"https://github.com/{repo}/releases/download"
