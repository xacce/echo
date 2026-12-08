import json
import shutil
from pathlib import Path

from . import bundles, index, local, triggers, versions
from .errors import EchoError
from .project import Project, write_text

IGNORE_LINE = "_echo/base.json"


def install(source: Path, repo: Path, bundle_names: list[str] = (), private: bool = False,
            slots: int | None = None) -> list[str]:
    """`private`: only this developer of the repo uses echo (see echo_lib/local.py); a private install stays
    private on reinstall."""
    source, repo = Path(source).resolve(), Path(repo).resolve()
    if not (repo / ".git").exists():
        raise EchoError(f"not a git repository: {repo}")
    proj = Project(repo)
    target = proj.echo_dir
    target.mkdir(exist_ok=True)
    private = private or proj.private
    if private or slots is not None:
        cfg = proj.config()
        if private:
            cfg["mode"] = "private"
        if slots is not None:
            cfg["slots"] = slots
        write_text(proj.config_path, json.dumps(cfg, indent=1) + "\n")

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
        skills = local.skills_source(proj) if private else repo / ".claude" / "skills"
        for skill in (source / "skills").iterdir():
            dst = skills / skill.name
            shutil.rmtree(dst, ignore_errors=True)
            shutil.copytree(skill, dst)

    for d in (proj.knowledge_dir, proj.hints_dir):
        d.mkdir(exist_ok=True)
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
    have = {l.strip() for l in lines}
    add = [l for l in [IGNORE_LINE] + (local.ignore_lines(proj) if private else []) if l not in have]
    if add:
        prefix = "" if not lines or gitignore.read_text(encoding="utf-8").endswith("\n") else "\n"
        with gitignore.open("a", encoding="utf-8", newline="\n") as f:
            f.write(prefix + "".join(f"{l}\n" for l in add))

    if versions.migrated(proj) is None:
        # a fresh install has nothing to migrate; an install older than versioning starts from 0.0.0
        versions.set_migrated(proj, old_version or ("0.0.0" if existing else versions.installed(proj)))
    index.write(proj)
    out = []
    if private:
        local.ensure(proj)
        triggers.add(proj, local.POST_CHECKOUT)
        triggers.install_hooks(proj)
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
