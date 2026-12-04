import shutil
from pathlib import Path

from . import bundles, index, versions
from .errors import EchoError
from .project import Project

IGNORE_LINE = "_echo/base.json"


def install(source: Path, repo: Path, bundle_names: list[str] = ()) -> list[str]:
    source, repo = Path(source).resolve(), Path(repo).resolve()
    if not (repo / ".git").exists():
        raise EchoError(f"not a git repository: {repo}")
    proj = Project(repo)
    target = proj.echo_dir
    target.mkdir(exist_ok=True)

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
        skills = repo / ".claude" / "skills"
        for skill in (source / "skills").iterdir():
            dst = skills / skill.name
            shutil.rmtree(dst, ignore_errors=True)
            shutil.copytree(skill, dst)

    for d in (proj.knowledge_dir, proj.hints_dir):
        d.mkdir(exist_ok=True)
    (target / ".gitignore").write_text("__pycache__/\n", encoding="utf-8", newline="\n")
    # hits.jsonl is append-only; union merge keeps both sides' lines instead of conflicting
    (target / ".gitattributes").write_text("hits.jsonl merge=union\n", encoding="utf-8", newline="\n")
    for f in (proj.areas_path, proj.tags_path, proj.history_path):
        if not f.exists():
            f.write_text("", encoding="utf-8")

    gitignore = repo / ".gitignore"
    lines = gitignore.read_text(encoding="utf-8").splitlines() if gitignore.exists() else []
    if IGNORE_LINE not in (l.strip() for l in lines):
        prefix = "" if not lines or gitignore.read_text(encoding="utf-8").endswith("\n") else "\n"
        with gitignore.open("a", encoding="utf-8", newline="\n") as f:
            f.write(f"{prefix}{IGNORE_LINE}\n")

    if versions.migrated(proj) is None:
        # a fresh install has nothing to migrate; an install older than versioning starts from 0.0.0
        versions.set_migrated(proj, old_version or ("0.0.0" if existing else versions.installed(proj)))
    index.write(proj)
    out = []
    pending = versions.pending(proj)
    if pending:
        out.append(f"echo {versions.installed(proj)}: {len(pending)} migration(s) to apply: "
                   "run `python _echo/echo.py migrations`")
    for name in bundle_names:
        out += bundles.install(proj, target / "bundles", name)
    available = bundles.status(proj, target / "bundles")
    out.append("bundles (install with `python _echo/echo.py bundle install NAME`):")
    out += [f"  {line}" for line in available]
    return out
