"""core:import of agents: the project's own agent skills of echo 1 (`claude-skills/<name>/`, those no bundle installed
and no unit of this set gives) go into the local unit's `skills/`; what echo 1 wrote into the agent files leaves them,
so `sync` (run after the import) writes echo 2's in their place: its lines in CLAUDE.md / AGENTS.md (a file left empty
goes), its hooks in `.claude/settings.json`, `.claude/settings.local.json` and `.codex/hooks.json` (a hook file stays,
`{}` at least: `.codex/` says the project uses Codex), and its skills' copies in `.claude/skills/<name>/` unchanged
since it installed them. Echo 1 wrote them into every worktree of the clone (its slots too): each is cleaned; in a
worktree other than the project's, a file git tracks there is left (it follows that worktree's commit)."""
import json
from pathlib import Path

from .session import AGENT_FILES

V1_HOOK_FILES = (".claude/settings.json", ".claude/settings.local.json", ".codex/hooks.json")
V1_LAUNCHER = "'_echo'/'echo.py'"  # echo 1's hook found the project's `_echo/echo.py`


def take(api, payload: dict) -> dict:
    v1, inst = Path(payload["v1"]), payload["installed"]
    files, root = inst["files"], api.project.root
    local = root / "_echo" / "local" / "skills"
    given = {fid.split("/", 2)[1] for fid, _ in api.point("agents:skills").files()}
    carried = set()
    for p in sorted((v1 / "claude-skills").rglob("*")):
        rel = p.relative_to(v1).as_posix()
        if not p.is_file() or rel in files or "__pycache__" in p.parts:
            continue
        name = rel.split("/")[1]
        if name in given:  # a unit gives a skill of that name: core lists the project's files of it as not carried
            continue
        dst = local / Path(rel).relative_to("claude-skills")
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(p.read_bytes())
        carried.add(name)
    notes = [f"{len(carried)} project skills into _echo/local/skills/"] if carried else []
    for wt in _worktrees(api, root):
        mine = _mine(api, wt, wt == root)
        found = (_links_out(api, wt, inst.get("links", []), mine) + _hooks_out(api, wt, inst.get("hooks", []), mine)
                 + _skills_out(api, wt, files, mine))
        notes += found if wt == root else [f"{wt}: {n}" for n in found]
    return {"took": [f"claude-skills/{n}" for n in sorted(carried)], "notes": notes}


def _worktrees(api, root: Path) -> list[Path]:
    """The clone's worktrees, the project's first."""
    out = [root]
    for line in api.git("worktree", "list", "--porcelain", cwd=root).splitlines():
        if line.startswith("worktree "):
            p = Path(line.split(" ", 1)[1])
            if p.is_dir() and p.resolve() != root.resolve():
                out.append(p)
    return out


def _mine(api, wt: Path, project: bool):
    """Whether the import may change the file `rel` of worktree `wt`: any in the project's (its result is committed),
    only an untracked one in another (a tracked one follows that worktree's commit, a change would make it dirty)."""
    def ok(rel: str) -> bool:
        return project or not api.git("ls-files", "--", rel, cwd=wt, check=False)
    return ok


def _links_out(api, root: Path, links: list[str], mine) -> list[str]:
    out = []
    for name in AGENT_FILES:
        p = root / name
        if not links or not p.is_file() or not mine(name):
            continue
        lines = p.read_text(encoding="utf-8-sig").splitlines()
        kept = [x for x in lines if x.strip() not in links]
        if len(kept) == len(lines):
            continue
        text = "\n".join(kept).strip()
        if text:
            p.write_text(text + "\n", encoding="utf-8", newline="\n")
        else:
            p.unlink()
        out.append(f"{name}: echo 1's lines out ({len(lines) - len(kept)})")
    return out


def _hooks_out(api, root: Path, hooks: list[str], mine) -> list[str]:
    """Each recorded hook `EVENT 'matcher' 'args'`: the groups of EVENT with that matcher whose commands are all echo
    1's launcher."""
    wanted = {}
    for h in hooks:
        event, _, rest = h.partition(" ")
        matcher = rest.split("'")[1] if rest.count("'") >= 2 else ""
        wanted.setdefault(event, set()).add(matcher)
    out = []
    for name in V1_HOOK_FILES:
        p = root / name
        if not wanted or not p.is_file() or not mine(name):
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8-sig") or "{}")
        except ValueError as e:
            raise api.EchoError(f"{name}: {e}")
        events = doc.get("hooks") if isinstance(doc, dict) else None
        if not isinstance(events, dict):
            continue
        n = 0
        for event, matchers in wanted.items():
            groups = events.get(event)
            if not isinstance(groups, list):
                continue
            keep = [g for g in groups if not _echo1_group(g, matchers)]
            n += len(groups) - len(keep)
            if keep:
                events[event] = keep
            else:
                del events[event]
        if not n:
            continue
        if not events:
            del doc["hooks"]
        if doc or name == ".codex/hooks.json":
            p.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8", newline="\n")
        else:
            p.unlink()
        out.append(f"{name}: echo 1's hook out")
    return out


def _echo1_group(group, matchers: set[str]) -> bool:
    hooks = group.get("hooks") if isinstance(group, dict) else None
    return (isinstance(group, dict) and group.get("matcher", "") in matchers and isinstance(hooks, list) and hooks
            and all(isinstance(h, dict) and V1_LAUNCHER in str(h.get("command", "")) for h in hooks))


def _skills_out(api, root: Path, files: dict, mine) -> list[str]:
    """echo 1 copied its bundles' `claude-skills/<name>/` to `.claude/skills/<name>/`: the copies still as installed go."""
    gone = set()
    for rel, h in files.items():
        if not rel.startswith("claude-skills/"):
            continue
        p = root / ".claude" / "skills" / rel[len("claude-skills/"):]
        if p.is_file() and mine(p.relative_to(root).as_posix()) and api.echo1_file_hash(p) == h:
            p.unlink()
            gone.add(rel.split("/")[1])
            d = p.parent
            while d != root / ".claude" and d.is_dir() and not any(d.iterdir()):
                d.rmdir()
                d = d.parent
    return [f".claude/skills/{n}: echo 1's copy out" for n in sorted(gone)]
