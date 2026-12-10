"""Agent files: what installed bundles put outside `_echo/` for the agent: link lines, agent hooks and Claude skills.

A bundle declares a link line (`link` in bundle.json), agent hooks (`hooks`: `[EVENT, MATCHER, COMMAND]`, run by
the agent itself on its own events) and Claude skills (`files/claude-skills/<name>/`, delivered to
`_echo/claude-skills/<name>/`). The core places them by mode:

- shared: the line goes to CLAUDE.md and AGENTS.md (created if missing), the hooks to `.claude/settings.json` and
  `.codex/hooks.json` next to the project's own hooks, the skills to `.claude/skills/<name>/`; all committed.
- private (only this developer uses echo): the line goes to CLAUDE.local.md, the hooks to
  `.claude/settings.local.json` and `.codex/hooks.json` (unless the team tracks it), the skills to
  `.claude/skills/`, all ignored through `<git-common-dir>/info/exclude` (one per clone, every worktree and
  branch, nothing in the team's `.gitignore`). `echo.py local` writes them, bound to `git:post-checkout`, so a new worktree or slot
  gets them on checkout.
"""
import json
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from . import triggers
from .errors import EchoError
from .project import write_text

AGENT_FILES = ("CLAUDE.md", "AGENTS.md")
LOCAL_FILE = "CLAUDE.local.md"
SKILLS_DIR = "claude-skills"
POST_CHECKOUT = triggers.Binding("git:post-checkout", "echo.py", ("local",))
SKILL_GLOBS = ("echo", "echo-*")
# __pycache__: on a branch without _echo/, its .gitignore is gone too
HOOK_FILES = (".claude/settings.json", ".codex/hooks.json")  # Claude Code, Codex: the same `hooks` layout
LOCAL_HOOK_FILES = (".claude/settings.local.json", ".codex/hooks.json")
EXCLUDE = ([f"/{LOCAL_FILE}", "/_echo/base.json", "/_echo/**/__pycache__/"] + [f"/{f}" for f in LOCAL_HOOK_FILES]
           + [f"/.claude/skills/{g}/" for g in SKILL_GLOBS])


def skills_source(project) -> Path:
    return project.echo_dir / SKILLS_DIR


def links(project) -> list[str]:
    """The link lines of the installed bundles, from `_echo/bundles.json`."""
    if not project.bundles_path.exists():
        return []
    rec = json.loads(project.bundles_path.read_text(encoding="utf-8"))
    return list(dict.fromkeys(k[5:] for r in rec.values() for k in r["items"] if k.startswith("link:")))


def link_files(project) -> tuple[str, ...]:
    return (LOCAL_FILE,) if project.private else AGENT_FILES


def _lines(project, name: str, lines: list[str]) -> list[str]:
    # Claude Code skips AGENTS.md once CLAUDE.local.md exists: import it so the developer's agent still reads it
    agents_only = (project.root / "AGENTS.md").exists() and not (project.root / "CLAUDE.md").exists()
    return ["@AGENTS.md", *lines] if name == LOCAL_FILE and agents_only and lines else lines


def has_link(project, line: str) -> bool:
    return all((p := project.root / n).exists() and line in p.read_text(encoding="utf-8-sig").splitlines()
               for n in link_files(project))


def ensure_links(project, lines: list[str] | None = None) -> None:
    lines = links(project) if lines is None else lines
    for name in link_files(project):
        p = project.root / name
        raw = p.read_bytes() if p.exists() else b""
        have = {l.strip() for l in raw.decode("utf-8-sig", "replace").splitlines()}
        add = [l for l in _lines(project, name, lines) if l not in have]
        if not add:
            continue
        sep = b"" if not raw else b"\n" if raw.endswith(b"\n") else b"\n\n"
        p.write_bytes(raw + sep + "".join(f"{l}\n" for l in add).encode("utf-8"))


def remove_link(project, line: str, names: tuple[str, ...] | None = None) -> list[str]:
    """Drops the line from the agent files; a file left empty (or holding only the `@AGENTS.md` import echo
    added) is deleted. Returns the files changed."""
    done = []
    for name in link_files(project) if names is None else names:
        p = project.root / name
        if not p.exists() or line not in (text := p.read_text(encoding="utf-8-sig")).splitlines():
            continue
        rest = [l for l in text.splitlines() if l.strip() != line]
        if name == LOCAL_FILE and [l for l in rest if l.strip()] == ["@AGENTS.md"]:
            rest = []
        rest_text = "\n".join(rest).strip()
        if rest_text:
            write_text(p, rest_text + "\n")
        else:
            p.unlink()
        done.append(name)
    return done


# --- agent hooks: `{"hooks": {EVENT: [{"matcher": M, "hooks": [{"type": "command", "command": C}]}]}}` ---------
#
# A bundle's hook is `[EVENT, MATCHER, ARGS]`: ARGS are echo.py's arguments, run through a launcher that finds the
# project from Claude Code's CLAUDE_PROJECT_DIR or the hook's cwd (any folder below the root) and never fails: no
# echo.py (a branch without `_echo/`) is silence, not an error, and never exit 2, which blocks a person's prompt.
# echo's hook is known by its event and command; a matcher the project changed stays the project's.

HOOK_ARGS_RE = re.compile(r"[a-z0-9_ -]+")
LAUNCHER = ("import os,sys,pathlib as p,subprocess as s;"
            "g=lambda d:next((q for q in (d,*d.parents) if (q/'.git').exists()),d)/'_echo'/'echo.py';"
            "f=[x for x in (g(p.Path(d).resolve()) for d in (os.environ.get('CLAUDE_PROJECT_DIR'),os.getcwd()) if d)"
            " if x.is_file()];f and s.run([sys.executable,str(f[0]),'--root',str(f[0].parent.parent),{args}])")


def hook_command(args: str) -> str:
    """The shell command for echo.py ARGS: one `python -c` with no `$`, backslash or inner double quote, so sh,
    cmd and PowerShell all pass it as is."""
    if not HOOK_ARGS_RE.fullmatch(args):
        raise EchoError(f"hook args {args!r}: lowercase words only")
    return 'python -c "' + LAUNCHER.format(args=",".join(f"'{a}'" for a in args.split())) + '"'


def hooks(project) -> list[str]:
    """The hook lines (`EVENT MATCHER ARGS`, shell-quoted) of the installed bundles."""
    if not project.bundles_path.exists():
        return []
    rec = json.loads(project.bundles_path.read_text(encoding="utf-8"))
    return list(dict.fromkeys(k[5:] for r in rec.values() for k in r["items"] if k.startswith("hook:")))


def _parse(line: str) -> tuple[str, str, str]:
    """(event, matcher, command); a recorded line whose last part is not echo.py's arguments is a whole command."""
    event, matcher, args = shlex.split(line)
    return event, matcher, hook_command(args) if HOOK_ARGS_RE.fullmatch(args) else args


def _hook_files(project) -> tuple[list[str], list[str]]:
    """The files echo's hooks go to, and the ones skipped with why. Claude Code's always; Codex's where the project
    has `.codex/` (a project without it gets no Codex folder; echo's codex runs get the index in the prompt);
    private mode skips a file the team tracks: echo's hook would show in their diff."""
    claude, codex = HOOK_FILES if not project.private else LOCAL_HOOK_FILES
    if not (project.root / ".codex").is_dir():
        return [claude], [f"{codex}: no .codex/ in the project"]
    if project.private and _git(project, "ls-files", "--", codex).strip():
        return [claude], [f"{codex}: the team tracks it (private mode)"]
    return [claude, codex], []


def hook_files(project) -> list[str]:
    return _hook_files(project)[0]


def skipped_hook_files(project) -> list[str]:
    return _hook_files(project)[1] if hooks(project) else []


def _read_hooks(p: Path) -> dict:
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig") or "{}")
    except ValueError as e:
        raise EchoError(f"{p.name}: not valid JSON ({e}); fix it, then run `python _echo/echo.py bundle upgrade`")
    if not isinstance(data, dict) or not isinstance(data.get("hooks", {}), dict):
        raise EchoError(f"{p.name}: expected an object with a `hooks` object")
    return data


def check_hook_files(project) -> None:
    """Before a bundle operation changes anything: every hook file echo would write is readable."""
    errs = []
    for name in hook_files(project):
        try:
            _read_hooks(project.root / name)
        except EchoError as e:
            errs.append(f"{name}: {e}")
    if errs:
        raise EchoError("nothing was changed:\n" + "\n".join(errs))


def _groups(data: dict, event: str) -> list:
    groups = data.get("hooks", {}).get(event, [])
    return groups if isinstance(groups, list) else []


def _ours(group, command: str) -> bool:
    return isinstance(group, dict) and isinstance(group.get("hooks"), list) and any(
        isinstance(h, dict) and h.get("command") == command for h in group["hooks"])


def has_hook(project, line: str) -> bool:
    """In Claude Code's file, the one always written; Codex's follows it on every bundle operation (`place`)."""
    event, _, command = _parse(line)
    try:
        return any(_ours(g, command) for g in _groups(_read_hooks(project.root / hook_files(project)[0]), event))
    except EchoError:
        return False


def _write_hooks(p: Path, data: dict) -> None:
    """In the file's own style: its indent (2 when new), line ends and BOM."""
    raw = p.read_bytes() if p.exists() else b""
    text = raw.decode("utf-8-sig", "replace")
    m = re.search(r"^\{\s*\n([ \t]+)\S", text)
    indent = (m.group(1) if "\t" in m.group(1) else len(m.group(1))) if m else 2
    out = json.dumps(data, ensure_ascii=False, indent=indent) + "\n"
    if b"\r\n" in raw:
        out = out.replace("\n", "\r\n")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes((b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b"") + out.encode("utf-8"))


def ensure_hooks(project, lines: list[str] | None = None, strict: bool = True) -> list[str]:
    """Adds each missing hook as a group of its own; the project's hooks and settings stay as they are. A file that
    is not valid JSON: an error, or with `strict=False` left alone and named in the returned notes."""
    lines = hooks(project) if lines is None else lines
    notes = []
    for name in hook_files(project):
        p = project.root / name
        try:
            data = _read_hooks(p)
        except EchoError as e:
            if strict:
                raise
            notes.append(f"skipped {name}: {e}")
            continue
        add = [(e, m, c) for e, m, c in map(_parse, lines) if not any(_ours(g, c) for g in _groups(data, e))]
        if not add:
            continue
        for event, matcher, command in add:
            group = {**({"matcher": matcher} if matcher else {}), "hooks": [{"type": "command", "command": command}]}
            data.setdefault("hooks", {}).setdefault(event, []).append(group)
        _write_hooks(p, data)
    return notes


def remove_hook(project, line: str, names: tuple[str, ...] | None = None) -> list[str]:
    """Takes echo's hook out of every file that has it; a group, event or file left empty goes too. Returns the
    files changed."""
    event, _, command = _parse(line)
    done = []
    for name in (*HOOK_FILES, *LOCAL_HOOK_FILES) if names is None else names:
        p = project.root / name
        if name in done or not p.exists():
            continue
        try:
            data = _read_hooks(p)
        except EchoError:
            continue
        groups = _groups(data, event)
        if not any(_ours(g, command) for g in groups):
            continue
        for g in groups:
            if _ours(g, command):
                g["hooks"] = [h for h in g["hooks"] if not (isinstance(h, dict) and h.get("command") == command)]
        data["hooks"][event] = [g for g in groups if not isinstance(g, dict) or g.get("hooks")]
        if not data["hooks"][event]:
            del data["hooks"][event]
        if not data["hooks"]:
            del data["hooks"]
        if data:
            _write_hooks(p, data)
        else:
            p.unlink()
            if p.parent.name != ".codex":  # the project's sign that it uses Codex: it stays
                _prune_empty(p.parent, project.root)
        done.append(name)
    return done


def _prune_empty(d: Path, stop: Path) -> None:
    if d != stop and d.is_dir() and not any(d.iterdir()):
        d.rmdir()


def _git(project, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(project.root), *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise EchoError(f"git {args[0]}: {r.stderr.strip()}")
    return r.stdout


def exclude(project) -> None:
    """Ignores the local files in this clone only."""
    p = Path(_git(project, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()) / "info" / "exclude"
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    want = EXCLUDE + [f"/.claude/skills/{n}/" for n in _skill_names(project)]
    add = list(dict.fromkeys(l for l in want if l not in {x.strip() for x in text.splitlines()}))
    if add:
        p.parent.mkdir(parents=True, exist_ok=True)
        sep = "" if not text or text.endswith("\n") else "\n"
        p.write_text(text + sep + "".join(f"{l}\n" for l in add), encoding="utf-8", newline="\n")


def unshare(project) -> list[str]:
    """Shared → private: drops the bundles' links from CLAUDE.md / AGENTS.md and their hooks from the shared hook
    files, and stops tracking the bundles' Claude skills, so the team's agents no longer see echo. Returns what
    changed; the developer commits it."""
    out = []
    for line in links(project):
        out += [f"removed the echo link from {n}" for n in remove_link(project, line, AGENT_FILES)]
    emptied = list(dict.fromkeys(n for line in hooks(project) for n in remove_hook(project, line, HOOK_FILES)))
    out += [f"removed the echo hook from {n}" for n in emptied]
    # a hook file that held only echo's is gone: out of the index too, so the private one is not taken for the team's
    gone = [n for n in emptied if not (project.root / n).exists()]
    if gone and _git(project, "ls-files", "--", *gone).strip():
        _git(project, "rm", "-q", "--cached", "--ignore-unmatch", "--", *gone)
    globs = [f".claude/skills/{g}" for g in (*SKILL_GLOBS, *_skill_names(project))]
    tracked = _git(project, "ls-files", "--", *globs).splitlines()
    dirs = sorted({"/".join(f.split("/")[:3]) for f in tracked})
    if dirs:
        _git(project, "rm", "-r", "-q", "--cached", "--", *dirs)
        out += [f"untracked {d}" for d in dirs]
    return out


def _skill_names(project) -> list[str]:
    src = skills_source(project)
    return sorted(p.name for p in src.iterdir() if p.is_dir()) if src.is_dir() else []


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


def drop_skill(project, name: str) -> None:
    """A bundle took its Claude skill away."""
    shutil.rmtree(project.root / ".claude" / "skills" / name, ignore_errors=True)


def place(project) -> list[str]:
    """Writes the missing or stale links, hooks and Claude skills of the installed bundles; returns what it wrote,
    and `skipped ...` for a hook file it could not read (it never stops a checkout or a bundle operation)."""
    done = []
    names = (*link_files(project), *hook_files(project))
    before = {n: (p.read_bytes() if (p := project.root / n).exists() else None) for n in names}
    ensure_links(project)
    skipped = ensure_hooks(project, strict=False)
    done += [n for n, b in before.items() if ((p := project.root / n).read_bytes() if p.exists() else None) != b]
    for name in _skill_names(project):
        if _sync(skills_source(project) / name, project.root / ".claude" / "skills" / name):
            done.append(f".claude/skills/{name}")
    if project.private and done:
        exclude(project)
    return done + skipped


def ensure(project) -> list[str]:
    """`echo.py local`: this worktree's files in private mode. Shared mode: nothing (they are committed)."""
    return place(project) if project.private else []
