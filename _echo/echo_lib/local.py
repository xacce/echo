"""Private mode: per-worktree files echo keeps out of git, so the team's agents never see echo.

CLAUDE.local.md links `_echo/index.md`; `.claude/skills/<name>/` are copies of `_echo/claude-skills/<name>/`
(committed with `_echo`, so every clone and worktree has them). `echo.py local` writes both; private install
binds it to `git:post-checkout`, so a new worktree or slot gets them on checkout. They are ignored through
`<git-common-dir>/info/exclude`: one per clone, every worktree and branch, nothing in the team's `.gitignore`.
"""
import subprocess
from pathlib import Path

from . import index, triggers
from .errors import EchoError

SKILLS_DIR = "claude-skills"
POST_CHECKOUT = triggers.Binding("git:post-checkout", "echo.py", ("local",))
SKILL_GLOBS = ("echo", "echo-*")
# __pycache__: on a branch without _echo/, its .gitignore is gone too
EXCLUDE = ([f"/{index.LOCAL_FILE}", "/_echo/base.json", "/_echo/**/__pycache__/"]
           + [f"/.claude/skills/{g}/" for g in SKILL_GLOBS])


def skills_source(project) -> Path:
    return project.echo_dir / SKILLS_DIR


def _git(project, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(project.root), *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise EchoError(f"git {args[0]}: {r.stderr.strip()}")
    return r.stdout


def exclude(project) -> None:
    """Ignores the local files in this clone only."""
    p = Path(_git(project, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()) / "info" / "exclude"
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    add = [l for l in EXCLUDE if l not in {x.strip() for x in text.splitlines()}]
    if add:
        p.parent.mkdir(parents=True, exist_ok=True)
        sep = "" if not text or text.endswith("\n") else "\n"
        p.write_text(text + sep + "".join(f"{l}\n" for l in add), encoding="utf-8", newline="\n")


def unshare(project) -> list[str]:
    """Shared → private: drops the echo link from CLAUDE.md / AGENTS.md and stops tracking the echo skills,
    so the team's agents no longer see echo. Returns what changed; the developer commits it."""
    out = [f"removed the echo link from {n}" for n in index.remove_links(project)]
    tracked = _git(project, "ls-files", "--", *[f".claude/skills/{g}" for g in SKILL_GLOBS]).splitlines()
    dirs = sorted({"/".join(f.split("/")[:3]) for f in tracked})
    if dirs:
        _git(project, "rm", "-r", "-q", "--cached", "--", *dirs)
        out += [f"untracked {d}" for d in dirs]
    return out


def _files(d: Path) -> dict[str, bytes]:
    if not d.is_dir():
        return {}
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts}


def _sync(src: Path, dst: Path) -> bool:
    want, have = _files(src), _files(dst)
    if want == have:
        return False
    for rel in have.keys() - want.keys():
        (dst / rel).unlink()
    for rel, data in want.items():
        if have.get(rel) != data:
            (dst / rel).parent.mkdir(parents=True, exist_ok=True)
            (dst / rel).write_bytes(data)
    return True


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
        if _sync(skill, project.root / ".claude" / "skills" / skill.name):
            done.append(f".claude/skills/{skill.name}")
    return done
