"""The index: the tags and areas an agent picks from first, made from the set each time (no file). It reaches the
agent through agents:context (the session hook, the top of a codex or opencode task's prompt); `catalog index`
prints it too."""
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


def context(api, payload) -> str:
    """agents:context: the index, when the set has any knowledge to pick from."""
    cat = Catalog(api)
    return render(cat) if cat.tags.active or cat.areas.active else ""
