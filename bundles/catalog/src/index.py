"""The index: the tags and areas an agent picks from first, made from the set each time (no file). It reaches the
agent through agents:context (the session hook, the top of a codex or opencode task's prompt); `catalog index`
prints it too."""
from pathlib import Path

from .catalog import Catalog

CMD = "python _echo/client/echo.py catalog"

HEAD = f"""# echo: project knowledge

Before any task:
1. Pick the tags and areas below that are yours, by their descriptions. A project may have no areas.
2. Run `{CMD} prompt [--area A ...] [--tag T ...]` and follow what it prints.
3. Areas nest: `prompt` lists the children of every area it was given. When a child fits the task, run `prompt`
   again with the child (`--area parent.child`) and the same tags. Go down only as far as the task needs.
4. Not sure which area holds it: `{CMD} search WORD [WORD]` (one or two words of the task) prints the matching
   knowledge from every area and tag, best first.

Learned a rule the next agent should know: `{CMD} hint add [--area A] [--tag T] "text"`.
An area or tag you need is missing: `{CMD} request area|tag NAME "why"`.
Knowledge, areas and tags change only with the user's consent.
"""


def _list(d, names: list[str]) -> str:
    return "".join(f"- `{n}`: {d.description(n)}\n" for n in names) or "(none)\n"


def render(cat: Catalog) -> str:
    return f"{HEAD}\n## Tags\n\n{_list(cat.tags, cat.tags.active)}\n## Areas\n\n{_list(cat.areas, cat.areas.roots())}"


def text(api, context: bool = False) -> str:
    """The index of api's worktree; with `context`, nothing when the set has no areas or tags to pick from."""
    cat = Catalog(api)
    if context and not (cat.tags.active or cat.areas.active):
        return ""
    return render(cat)


def _worktree(api, root) -> Path:
    """The worktree of this clone a working directory belongs to: its Git top level when its common directory is
    this clone's, else api's project (no root, no Git worktree or another clone)."""
    if not root:
        return api.project.root
    path = str(Path(root).resolve())
    try:
        top = api.git("rev-parse", "--show-toplevel", cwd=path)
        common = api.git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=path)
    except api.EchoError:
        return api.project.root
    if not top or Path(common).resolve() != Path(api.project.common_dir).resolve():
        return api.project.root
    return Path(top).resolve()


def context(api, payload) -> str:
    """agents:context: the index of the worktree payload['root'] names, when it has any knowledge to pick from.
    The caller's api may belong to another worktree (the runner calls from the main checkout for a slot): a child
    of this set runs for that worktree, with its own local unit, files and settings."""
    root = _worktree(api, payload.get("root") if payload else None)
    if root.resolve() != api.project.root.resolve():
        r = api.run("catalog", "index", ["--context"], root=root, capture_output=True, text=True,
                    encoding="utf-8", errors="replace")
        if r.returncode != 0:
            raise api.EchoError(r.stderr.strip() or f"catalog index failed (exit code {r.returncode})")
        return r.stdout
    return text(api, True)
