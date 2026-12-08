"""Private mode: per-worktree files echo keeps out of git, so the team's agents never see echo.

CLAUDE.local.md links `_echo/index.md`; `.claude/skills/<name>/` are copies of `_echo/claude-skills/<name>/`
(committed with `_echo`, so every clone and worktree has them). `echo.py local` writes both; private install
binds it to `git:post-checkout`, so a new worktree or slot gets them on checkout.
"""
import shutil
from pathlib import Path

from . import index, triggers

SKILLS_DIR = "claude-skills"
POST_CHECKOUT = triggers.Binding("git:post-checkout", "echo.py", ("local",))


def skills_source(project) -> Path:
    return project.echo_dir / SKILLS_DIR


def ignore_lines(project) -> list[str]:
    """Root `.gitignore` lines for the local files."""
    src = skills_source(project)
    names = sorted(p.name for p in src.iterdir() if p.is_dir()) if src.is_dir() else []
    return [f"/{index.LOCAL_FILE}"] + [f"/.claude/skills/{n}/" for n in names]


def _files(d: Path) -> dict[str, bytes]:
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*") if p.is_file()} if d.is_dir() else {}


def ensure(project) -> list[str]:
    """Writes the missing or stale local files; returns what it wrote. Shared mode: nothing."""
    if not project.private:
        return []
    done = []
    link = project.root / index.LOCAL_FILE
    before = link.read_bytes() if link.exists() else None
    index.ensure_links(project)
    if link.read_bytes() != before:
        done.append(index.LOCAL_FILE)
    src = skills_source(project)
    for skill in sorted(p for p in src.iterdir() if p.is_dir()) if src.is_dir() else []:
        dst = project.root / ".claude" / "skills" / skill.name
        if _files(dst) != _files(skill):
            shutil.rmtree(dst, ignore_errors=True)
            shutil.copytree(skill, dst, ignore=shutil.ignore_patterns("__pycache__"))
            done.append(f".claude/skills/{skill.name}")
    return done
