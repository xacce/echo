import shutil
from pathlib import Path

from . import bundles, index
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

    if source != target:
        shutil.copy2(source / "echo.py", target / "echo.py")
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

    index.write(proj)
    out = []
    for name in bundle_names:
        out += bundles.install(proj, target / "bundles", name)
    available = bundles.status(proj, target / "bundles")
    out.append("bundles (install with `python _echo/echo.py bundle install NAME`):")
    out += [f"  {line}" for line in available]
    return out
