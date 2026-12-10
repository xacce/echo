"""The index: the tags and areas agents pick from first. `python _echo/echo.py index` prints it, made from the
dictionaries each time: no file to commit, so branches that add areas or tags never conflict over it. CLAUDE.md /
AGENTS.md only link to the command (the bundle's `link`, placed by the core; in private mode the link lives in the
ignored CLAUDE.local.md). The agent's own hooks (the bundle's `hooks`, placed by the core) print it at the start of
every session, after a compaction and a clear (`hook session`), and one line on every prompt (`hook prompt`), so it
reaches the agent whether or not it follows the link."""
import os

from echo_lib import local

from .knowledge import read_md

# The agent's hook prints the index; the link is for an agent without one (opencode, any other).
LINK = ("The echo index (tags, areas) is printed into your context when a session starts; if you do not "
        "see it, run `python _echo/echo.py index` before any task and follow what it prints.")

HEAD = """# echo: project knowledge

Before any task:
1. Pick the tags and areas below that are yours, by their descriptions. A project may have no areas.
2. Run `python _echo/echo.py prompt [--area A ...] [--tag T ...]` and follow what it prints.
3. Areas nest: `prompt` lists the children of every area it was given. When a child fits the task, run `prompt`
   again with the child (`--area parent.child`) and the same tags. Go down only as far as the task needs.
4. Not sure which area holds it: `python _echo/echo.py search WORD [WORD]` (one or two words of the task)
   prints the matching knowledge from every area and tag, best first.

Learned a rule the next agent should know: `python _echo/echo.py hint add [--area A] [--tag T] "text"`.
An area or tag you need is missing: `python _echo/echo.py request area|tag NAME "why"`.
Do not edit `_echo/` by hand and do not change knowledge without the user's consent.
"""


JOB_ENV = "ECHO_AGENT_JOB"  # set by the agents bundle: `tool` (a helper call: nothing), `task` (a runner session)
INDEX_ENV = "ECHO_AGENT_INDEX"  # `prompt`: the agents bundle put the index on top of the first prompt
PROMPT_LINE = ("echo: a new task? Pick its tags and areas from the index (`python _echo/echo.py index`) and run "
               "`python _echo/echo.py prompt --area A --tag T` before you start it.\n")
SHORT_PROMPT = 4  # words: fewer is a reply in the same work ("ok", "go on"), not a new task


def hook(project, event: str, payload: dict | None = None) -> str:
    """What the agent's hook adds to its context. `session` (start, resume, clear, compaction): the index, except
    on the start of a run whose first prompt carries it already. `prompt`: one line for a person's prompt that can
    be a new task. Nothing for a helper call. `payload`: the JSON the agent sends on stdin (`source`, `prompt`)."""
    payload = payload or {}
    job = os.environ.get(JOB_ENV)
    if job == "tool":
        return ""
    if event == "session":
        source = payload.get("source")
        given = os.environ.get(INDEX_ENV) == "prompt" and source == "startup"
        resumed = job == "task" and source == "resume"  # the runner's repeat message: the transcript has it
        return "" if given or resumed else render(project)
    if job == "task" or len(str(payload.get("prompt", "x " * SHORT_PROMPT)).split()) < SHORT_PROMPT:
        return ""  # a task session is one task: it has the index
    return PROMPT_LINE


def _list(d, names: list[str]) -> str:
    return "".join(f"- `{n}`: {d.description(n)}\n" for n in names) or "(none)\n"


def render(project) -> str:
    tags, areas = project.tags(), project.areas()
    return f"{HEAD}\n## Tags\n\n{_list(tags, tags.active)}\n## Areas\n\n{_list(areas, areas.roots())}"


def problems(project) -> list[str]:
    errs = []
    for name in () if project.private else local.AGENT_FILES:  # CLAUDE.local.md is not committed: no check on it
        p = project.root / name
        if not p.exists() or LINK not in read_md(p):
            errs.append(f"{name}: no link to the echo index: run `python _echo/echo.py index`")
    return errs
