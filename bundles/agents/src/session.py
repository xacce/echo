"""The agent's files and its session context.

`agents:context` (call): what every unit puts in front of an agent (catalog: the index). `agents session` prints
it: the SessionStart hook of Claude Code and Codex runs it, through a launcher that finds the project's client from
CLAUDE_PROJECT_DIR or the cwd and never fails. Codex and opencode tasks get the same text on top of their prompt
(`adapters.common.prompt`), as do Claude tasks when local disables `agents:agent-files`.

`core:sync`: one fixed line in CLAUDE.md and AGENTS.md (for an agent with no hook), the hook in
`.claude/settings.local.json` (and `.codex/hooks.json` where the project has `.codex/`), and the files of the
`agents:skills` point as `.claude/skills/<path>`.
"""
import json
import os
import sys

JOB_ENV = "ECHO_AGENT_JOB"  # `tool`: a helper call (nothing); `task`: a runner task session
INDEX_ENV = "ECHO_AGENT_INDEX"  # `prompt`: the task's first prompt carries the context already
# Who is an agent: a job of this unit, or a session of a known agent harness (claude, codex, opencode, others that
# set AI_AGENT). Units that refuse agents something (catalog's knowledge guard) ask `is_agent`.
AGENT_ENV = (JOB_ENV, "CLAUDECODE", "AI_AGENT", "CODEX_SANDBOX", "OPENCODE")

LINE = ("The echo context is printed into your session when it starts; if you do not see it, run "
        "`python _echo/client/echo.py agents session` before any task and follow what it prints.")
MATCHER = "startup|resume|clear|compact"
LAUNCHER = ("import os,sys,pathlib as p,subprocess as s;"
            "g=lambda d:next((q for q in (d,*d.parents) if (q/'_echo'/'client'/'echo.py').is_file()),None);"
            "f=[x for x in (g(p.Path(d).resolve()) for d in (os.environ.get('CLAUDE_PROJECT_DIR'),os.getcwd()) if d)"
            " if x];f and s.run([sys.executable,str(f[0]/'_echo'/'client'/'echo.py'),'agents','session'],cwd=str(f[0]))")
AGENT_FILES = ("CLAUDE.md", "AGENTS.md")
HOOK_FILES = (".claude/settings.local.json", ".codex/hooks.json")


def hook(python: str) -> str:
    """The SessionStart command: `python` (api.python_launcher()) runs the launcher that finds the project's client.
    No $, backslash or inner double quote: sh, cmd and PowerShell pass it as is."""
    return python + ' -c "' + LAUNCHER + '"'


def python_launcher(api) -> str:
    """The Python command of the SessionStart hook: core's `api.python_launcher()`, or the same platform choice
    when a bundle-only build runs on a pinned core that predates the method."""
    method = getattr(api, "python_launcher", None)
    return method() if method else ("python" if sys.platform.startswith("win") else "python3")


def context(api, root=None) -> str:
    """Every contribution to agents:context, in order, a blank line between."""
    parts = [str(r).strip() for _, r in api.point("agents:context").call({"root": str(root or api.project.root)})]
    return "\n\n".join(p for p in parts if p) + "\n" if any(parts) else ""


def _payload() -> dict:
    """The JSON the agent sends its hook on stdin; {} when run by hand or unreadable."""
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace") or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def wanted(source: str | None) -> bool:
    """Whether a session start (`source`: startup, resume, clear, compact) gets the context: never for a helper call,
    not on the start of a task whose first prompt carries it, not on a task's resume (the transcript has it)."""
    job = os.environ.get(JOB_ENV)
    if job == "tool":
        return False
    if os.environ.get(INDEX_ENV) == "prompt" and source == "startup":
        return False
    return not (job == "task" and source == "resume")


def session(api, argv) -> int:
    """The SessionStart hook: the context, unless the session has it."""
    if wanted(_payload().get("source")):
        sys.stdout.write(context(api))
    return 0


def sync(api, payload) -> dict:
    root = api.project.root
    group = {"matcher": MATCHER, "hooks": [{"type": "command", "command": hook(python_launcher(api))}]}
    hook_files = [f for f in HOOK_FILES if f.startswith(".claude/") or (root / ".codex").is_dir()]
    files = [{"path": f".claude/skills/{fid.split('/', 1)[1]}", "text": p.read_text(encoding="utf-8")}
             for fid, p in api.point("agents:skills").files()]
    return {"files": files,
            "fragments": [{"path": f, "marker": "agents", "text": LINE} for f in AGENT_FILES]
            + [{"path": f, "json": ["hooks", "SessionStart"], "value": [group]} for f in hook_files]}


def is_agent(env=None) -> bool:
    env = os.environ if env is None else env
    return any(env.get(k) for k in AGENT_ENV)
