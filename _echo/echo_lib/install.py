import shutil
from pathlib import Path

from . import bundles, local, triggers, versions
from .errors import EchoError
from .project import Project

IGNORE_LINE = "_echo/base.json"


def install(source: Path, repo: Path, bundle_names: list[str] = (), private: bool = False,
            areas: dict[str, str] | None = None) -> list[str]:
    """`private`: only this developer of the repo uses echo (see echo_lib/local.py); a private install stays
    private on reinstall. `areas`: the area mapping of the last bundle in `bundle_names`."""
    source, repo = Path(source).resolve(), Path(repo).resolve()
    if not (repo / ".git").exists():
        raise EchoError(f"not a git repository: {repo}")
    proj = Project(repo)
    target = proj.echo_dir
    target.mkdir(exist_ok=True)
    out = []
    private = private or proj.private

    existing = (target / "echo.py").exists()
    old_version = versions.installed(proj)
    if source != target:
        shutil.copy2(source / "echo.py", target / "echo.py")
        shutil.copy2(source / "VERSION", target / "VERSION")
        mig = target / "migrations"
        shutil.rmtree(mig, ignore_errors=True)
        for v in versions.released(source / "migrations"):
            shutil.copytree(source / "migrations" / v, mig / v)
        for d in ("echo_lib", "bundles"):
            shutil.rmtree(target / d, ignore_errors=True)
            shutil.copytree(source / d, target / d, ignore=shutil.ignore_patterns("__pycache__"))

    (target / ".gitignore").write_text("__pycache__/\n", encoding="utf-8", newline="\n")
    # hits.jsonl is append-only; union merge keeps both sides' lines instead of conflicting
    # private: GitHub folds _echo files in PR diffs, so the team's reviewers do not read them
    attrs = "hits.jsonl merge=union\n" + ("* linguist-generated=true\n" if private else "")
    (target / ".gitattributes").write_text(attrs, encoding="utf-8", newline="\n")
    for f in (proj.areas_path, proj.tags_path, proj.history_path):
        if not f.exists():
            f.write_text("", encoding="utf-8")

    gitignore = repo / ".gitignore"
    lines = gitignore.read_text(encoding="utf-8").splitlines() if gitignore.exists() else []
    add = [] if private or IGNORE_LINE in {l.strip() for l in lines} else [IGNORE_LINE]  # private: info/exclude
    if add:
        prefix = "" if not lines or gitignore.read_text(encoding="utf-8").endswith("\n") else "\n"
        with gitignore.open("a", encoding="utf-8", newline="\n") as f:
            f.write(prefix + "".join(f"{l}\n" for l in add))

    if versions.migrated(proj) is None:
        # a fresh install has nothing to migrate; an install older than versioning starts from 0.0.0
        versions.set_migrated(proj, old_version or ("0.0.0" if existing else versions.installed(proj)))
    if (target / "index.md").exists() and bundles.CATALOG not in bundles.load_record(proj):
        # the catalog used to be echo's core: such a project gets the bundle, nothing moves or changes
        out += bundles.install(proj, target / "bundles", bundles.CATALOG, mode="take")
        if "core" in bundles.load_record(proj):  # its old check imports what moved into the catalog
            try:
                out += bundles.upgrade(proj, target / "bundles", ["core"])
            except bundles.BundleConflict as e:
                out.append(str(e))
    if private and not proj.private:
        out += local.unshare(proj)
        proj.save_config({**proj.config(), "mode": "private"})
    if private:
        local.exclude(proj)
        local.ensure(proj)
        triggers.add(proj, local.POST_CHECKOUT)
        triggers.install_hooks(proj)
        if triggers.team_hooks(proj):
            out.append(f"core.hooksPath {triggers.hooks_dir(proj)} holds the team's hooks: echo writes none, so "
                       "commit checks do not run; in a new worktree run `python _echo/echo.py local`")
    pending = versions.pending(proj)
    if pending:
        out.append(f"echo {versions.installed(proj)}: {len(pending)} migration(s) to apply: "
                   "run `python _echo/echo.py migrations`")
    for i, name in enumerate(bundle_names):
        out += bundles.install(proj, target / "bundles", name, areas=areas if i == len(bundle_names) - 1 else None)
    available = bundles.status(proj, target / "bundles")
    out.append("bundles (install with `python _echo/echo.py bundle install NAME`):")
    out += [f"  {line}" for line in available]
    return out
