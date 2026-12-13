"""Run coding agents (claude, codex, opencode) non-interactively: one call, or a parallel batch (exported).

Commands: `agents call` and `agents batch` (cli.py). Units call `call(api, job)` / `batch(api, jobs, ...)`.

A job is a dict with the call's fields: backend, model, effort, prompt_file, message, cwd, timeout, log; for
sessions also session (start a new session with this id) or resume (continue that session with the message only);
`"tools": false` for a plain answer with no tools (claude: none; codex: read-only sandbox; opencode and script: as
usual, so give them an empty cwd); `reply(job)` reads that answer from the log (opencode: `--format json`, its text
parts only, without the terminal's banner and tool lines).
`job`: what the run is for, set as ECHO_AGENT_JOB for the agent's hooks: `task` for a runner task session (the
project's context), `tool` for a helper call (nothing); default `tool`, and always `tool` with `"tools": false`.
Claude Code's hook prints the context. opencode has no command hooks, and Codex runs a project's hooks only once a
person trusted them, so a new `task` on either gets the context on top of its prompt, the `agents:context`
contributions (session.py; ECHO_AGENT_INDEX=prompt: a hook that does run then skips the start and prints after a
compaction); a context that cannot be made is said in the job's log. CLAUDE_PROJECT_DIR of the session that
started echo is not passed on: the agent's hooks find the project from their own. The agent runs on the set of
the caller (ECHO_BUILD, ECHO_HOME), or on the job's `build` (another set's path: the runner gives a task's chain's):
a job's `env` cannot change them.
`batch` prints a JSON list of {"id", "code", "seconds", "log"}; code 124 = timeout, 127 = CLI not found.
Timeout: none by default, the agent runs to the end; a job's `timeout` (seconds) stops it earlier.
With --check-clean DIR it fails (exit 1) when the agents changed the git working tree of DIR.
The agent's own output files are the caller's business; this script only runs the CLI and keeps its log.

Backends:
- claude: `claude -p --model M [--effort E]`, permissions bypassed, prompt + message on stdin.
- codex: `codex exec [resume ID] -m M [-c model_reasoning_effort=E]`, sandbox and approvals bypassed, prompt +
  message on stdin. A local model: M = `ollama/NAME` or `lmstudio/NAME` runs `--oss --local-provider P -m NAME`.
- opencode's local models are its own providers (`ollama/NAME` once opencode's config defines them).
- opencode: `opencode run --standalone -m M[#E] --auto --session ID -f TASK`, TASK = prompt + message in one file
  (next to the log): on Windows opencode is a .cmd shim that cuts a multi-line argument. `--standalone` is required:
  without it the session keeps running in the background service after the client is killed.
- script: M = `<unit> <command> [arg ...]` (words split on spaces): that command of a unit of the set, run on the
  job's set for the worktree holding the job's cwd (the project when the cwd is in none of this clone's), in the
  cwd, prompt + message on stdin, ECHO_AGENT_SESSION / ECHO_AGENT_RESUME set: a unit's agent without a model (a
  session a step runs itself), a project's own agent wrapper (a command of `local`), or a stand-in for tests.
Sessions (resume, the chat file): every backend. claude, opencode and script take the id given at start; codex
picks its own and prints it in the log (`session_of`). Chat: claude's and codex's JSONL transcripts; the log for
opencode (its chat is in its database, where `running_command` looks) and script.
A CLI not on PATH is also looked for where its desktop app puts it on Windows.
"""
import glob
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from echo import api as echo_api

from .adapters import claude, codex, opencode, tools
from .adapters.common import SPEND_KEYS
from .adapters.tools import APPX, LIMIT_RE, MONTHS, NETWORK_RE, appx_roots, network_error, usage_limit
from .process import JOBS, TIMEOUT_CODE, job_kind, spawn, worktree
from .session import INDEX_ENV, JOB_ENV, context

BACKENDS = ("claude", "codex", "opencode", "script")
LOCAL = ("ollama", "lmstudio")  # codex's local providers: a model `ollama/NAME` runs on the machine
SESSION_BACKENDS = BACKENDS
MISSING_CODE = 127
PROMPT_INDEX = ("codex", "opencode")  # backends whose task prompt carries the index
IGNORED_CHANGES = ("_echo/data/",)  # echo's own data: units write it, an agent's echo commands may
KEPT_ENV = ("ECHO_BUILD", "ECHO_HOME")  # the set the caller runs on: the agent's echo calls stay on it


def prompt_index(api, job: dict) -> tuple[str, str]:
    """For a new `task` on a backend in PROMPT_INDEX: (the project's context, ""), or ("", why it could not be
    made). ("", "") for any other job, and when no unit contributes to `agents:context`."""
    if job["backend"] not in PROMPT_INDEX or job.get("resume") or job_kind(job) != "task":
        return "", ""
    try:
        text = context(api, job.get("cwd") or api.project.root)
    except Exception as e:  # a contribution's failure is said in the job's log, the job still runs
        return "", str(e).strip()[-500:] or type(e).__name__
    return text.strip(), ""


def command(job: dict, head: str = "", api=None) -> tuple[list[str], str | None]:
    """The CLI argv and its stdin text for a job. `head`: the context for the top of the prompt (`prompt_index`).
    `api`: the caller's, needed by the script backend (a unit command's argv on the job's set)."""
    backend, model, effort = job["backend"], job["model"], job.get("effort")
    message = job.get("message") or ""
    if job.get("resume"):
        stdin = message + "\n"
    else:
        prompt = Path(job["prompt_file"]).read_text(encoding="utf-8")
        stdin = prompt + ("\n\n---\n\n" + message if message else "") + "\n"
        if head:
            stdin = head + "\n\n---\n\n" + stdin
    plain = job.get("tools") is False
    if backend == "claude":
        argv = ["claude", "-p", "--model", model] + (["--tools", ""] if plain else ["--dangerously-skip-permissions"])
        if job.get("resume"):
            argv += ["--resume", job["resume"]]
        elif job.get("session"):
            argv += ["--session-id", job["session"]]
        return argv + (["--effort", effort] if effort else []), stdin
    if backend == "codex":
        argv = ["codex", "exec"] + (["resume", job["resume"]] if job.get("resume") else [])
        provider, _, local = model.partition("/")
        argv += ["--oss", "--local-provider", provider, "-m", local] if provider in LOCAL and local else ["-m", model]
        argv += ["--skip-git-repo-check"]
        argv += ["--sandbox", "read-only"] if plain else ["--dangerously-bypass-approvals-and-sandbox"]
        return argv + (["-c", f"model_reasoning_effort={effort}"] if effort else []) + ["-"], stdin
    if backend == "opencode":
        # The message goes into the attached file, not argv: on Windows opencode is a .cmd shim and cmd.exe
        # cuts a multi-line argument at its first line break.
        task = None if job.get("resume") else Path(job["prompt_file"])
        if message or head or task is None:
            task = Path(job["log"]).with_suffix(".task.md") if job.get("log") else \
                Path(tempfile.mkstemp(suffix=".md", prefix="agents-task-")[1])
            task.parent.mkdir(parents=True, exist_ok=True)
            task.write_text(stdin, encoding="utf-8")
        m = f"{model}#{effort}" if effort else model
        sid = job.get("resume") or job.get("session")
        argv = ["opencode", "run", "--standalone", "-m", m, "--auto"] + (["--session", sid] if sid else [])
        argv += (["--format", "json"] if plain else []) + ["-f", str(task)]
        return argv + ["Execute the task in the attached file."], None
    if backend == "script":
        return script_argv(api, job), stdin
    raise ValueError(f"unknown backend {backend!r}, expected one of {', '.join(BACKENDS)}")


def script_argv(api, job: dict) -> list[str]:
    """The argv of a script job: its model `<unit> <command> [arg ...]` on the job's set, for the worktree holding its
    cwd (a slot), or the project when the cwd is in none of this clone's worktrees (an empty folder)."""
    words = str(job["model"]).split()
    if len(words) < 2:
        raise ValueError(f"script model {job['model']!r}: expected `<unit> <command> [arg ...]`")
    unit, cmd, args = words[0], words[1], words[2:]
    top = worktree(api, job["cwd"], strict=False) if job.get("cwd") else ""
    if top:
        try:
            return api.command(unit, cmd, args, build=job.get("build"), root=top)
        except echo_api.EchoError:  # a folder of another repository: the command runs for this project
            pass
    return api.command(unit, cmd, args, build=job.get("build"))


def timeout_of(job: dict) -> float | None:
    """The job's timeout in seconds; None (no limit) when unset."""
    return job.get("timeout") or None


def new_session(backend: str) -> str | None:
    """A fresh session id for a backend that takes one at start; None for codex, which picks its own."""
    if backend == "opencode":
        return "ses_echo" + uuid.uuid4().hex
    return str(uuid.uuid4()) if backend in ("claude", "script") else None


def session_of(job: dict) -> str | None:
    """The job's session id: the one it was given, or for codex the one it printed in the log."""
    sid = job.get("resume") or job.get("session")
    if sid or job["backend"] != "codex" or not job.get("log") or not Path(job["log"]).exists():
        return sid
    with open(job["log"], encoding="utf-8", errors="replace") as f:
        head = f.read(16384)
    m = re.search(r"^session id: ([0-9a-f-]{36})\s*$", head, re.M)
    return m.group(1) if m else None


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def opencode_db() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "opencode" / "opencode.db"


def resumable(backend: str, session: str | None, chat: str | None) -> bool:
    """Whether the backend still holds the session, so a resume goes on with what the agent knew: claude's and codex's
    transcript (`chat`) is on disk; opencode's session has messages in its database, which `opencode run --session`
    would otherwise start empty (another machine, a wiped database); script's log is its chat. A database that cannot
    be read says nothing: the session is taken as held."""
    if not session:
        return False
    if backend == "opencode":
        db = opencode_db()
        if not db.exists():
            return False
        try:
            c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
            try:
                return c.execute("SELECT 1 FROM session_message WHERE session_id=? LIMIT 1",
                                 (session,)).fetchone() is not None
            finally:
                c.close()
        except sqlite3.Error:
            return True
    return not chat or Path(chat).exists()


def chat_file(job: dict) -> Path | None:
    """The file the agent writes its chat to: claude's or codex's session transcript; the log for the others."""
    sid = session_of(job)
    if job["backend"] == "codex" and sid:
        found = glob.glob(str(codex_home() / "sessions" / "*" / "*" / "*" / f"rollout-*-{sid}.jsonl"))
        if found:
            return Path(found[0])
    if job["backend"] == "claude" and sid:
        base = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
        cwd = str(Path(job.get("cwd") or os.getcwd()).resolve())
        p = base / re.sub(r"[^A-Za-z0-9]", "-", cwd) / f"{sid}.jsonl"
        if p.exists():
            return p
        found = list(base.glob(f"*/{sid}.jsonl"))
        return found[0] if found else p
    return Path(job["log"]) if job.get("log") else None


def spend(backend: str, session: str | None, chat: Path | str | None, since: str, until: str | None = None) -> dict | None:
    """What the session spent between `since` and `until` (ISO times; until: now): {input, output, reasoning,
    cache_read, cache_write, messages, cost}; cost is None when the agent reports none (claude's transcript holds
    no cost). From claude's transcript (each message's usage once: a message is written again per content block),
    codex's (each turn's `last_token_usage`; its input counts the cached part, which goes to cache_read) or
    opencode's database. None for script, or when the source is missing."""
    if backend == "opencode" and session:
        return opencode.read_spend(opencode_db(), session, since, until)
    if backend not in ("claude", "codex") or not chat or not Path(chat).exists():
        return None
    reader = claude.read_spend if backend == "claude" else codex.read_spend
    return reader(Path(chat), since, until)


codex_spend = codex.codex_spend


CALLS = ("function_call", "custom_tool_call", "local_shell_call")  # codex transcript items


def running_command(chat: Path | None, backend: str = "", session: str | None = None) -> str | None:
    """When the agent waits for a command it started (a tool call with no result yet): the time the call was made,
    an ISO string. Read from claude's or codex's JSONL transcript, or opencode's database. None otherwise."""
    if backend == "opencode" and session:
        return _opencode_running(session)
    if chat is None or chat.suffix != ".jsonl" or not chat.exists():
        return None
    with open(chat, "rb") as f:
        f.seek(max(0, chat.stat().st_size - 256 * 1024))
        lines = f.read().decode("utf-8", "replace").splitlines()
    pending: dict[str, str] = {}
    for raw in lines:
        try:
            e = json.loads(raw)
            item = e.get("payload") if e.get("type") == "response_item" else None
            content = e.get("message", {}).get("content")
        except (ValueError, AttributeError):
            continue
        if isinstance(item, dict):
            kind = item.get("type", "")
            if kind in CALLS:
                pending[item.get("call_id")] = e.get("timestamp", "")
            elif kind.endswith("_output"):
                pending.pop(item.get("call_id"), None)
            continue
        for part in content if isinstance(content, list) else []:
            if isinstance(part, dict) and part.get("type") == "tool_use":
                pending[part.get("id")] = e.get("timestamp", "")
            elif isinstance(part, dict) and part.get("type") == "tool_result":
                pending.pop(part.get("tool_use_id"), None)
    return min(pending.values()) if pending else None


def _opencode_running(session: str) -> str | None:
    db = opencode_db()
    if not db.exists():
        return None
    try:
        c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            rows = c.execute("SELECT time_created, data FROM session_part WHERE session_id=? AND type='tool' "
                             "ORDER BY time_created DESC LIMIT 50", (session,)).fetchall()
        finally:
            c.close()
    except sqlite3.Error:
        return None
    times = [t for t, data in rows if json.loads(data).get("state", {}).get("status") in ("pending", "running")]
    if not times:
        return None
    return datetime.fromtimestamp(min(times) / 1000, timezone.utc).isoformat(timespec="seconds")


def find_exe(name: str) -> str | None:
    return tools.find_exe(name, appx_roots)


def _kill_tree(p: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
    else:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def kill(p: subprocess.Popen) -> None:
    """Stops the agent and every process it started."""
    _kill_tree(p)
    p.wait()


def start(api, job: dict, out) -> subprocess.Popen | None:
    """Starts the job's agent writing to the open file `out`; None when its CLI is not found (said in `out`).
    `env` in the job adds environment variables."""
    head, why = prompt_index(api, job)
    if why:
        out.write(f"[agents] the project's context is not in the prompt: {why}\n")
        out.flush()
    argv, stdin = command(job, head, api)
    exe = find_exe(argv[0])
    if exe is None:
        out.write(f"{argv[0]}: command not found\n")
        out.flush()
        return None
    base = api.env(job.get("build"))
    env = {k: v for k, v in base.items() if k not in ("CLAUDE_PROJECT_DIR", INDEX_ENV)}
    env.update({"ECHO_AGENT_SESSION": job.get("session") or "", "ECHO_AGENT_RESUME": job.get("resume") or "",
                **job.get("env", {}), JOB_ENV: job_kind(job), **({INDEX_ENV: "prompt"} if head else {}),
                **{k: base[k] for k in KEPT_ENV if k in base}})
    return spawn([exe, *argv[1:]], job.get("cwd") or None, out, env, stdin)


def call(api, job: dict) -> dict:
    """Run one job to the end or its timeout. Returns {"id", "code", "seconds", "log"}."""
    timeout = timeout_of(job)
    log = Path(job["log"]) if job.get("log") else Path(os.devnull)
    if job.get("log"):
        log.parent.mkdir(parents=True, exist_ok=True)
    res = {"id": job.get("id", ""), "log": str(log), "seconds": 0.0}
    began = time.monotonic()
    with open(log, "w", encoding="utf-8", errors="replace") as out:
        p = start(api, job, out)
        if p is None:
            return {**res, "code": MISSING_CODE}
        try:
            p.wait(timeout=timeout)
            code = p.returncode
        except subprocess.TimeoutExpired:
            kill(p)
            out.write(f"\n[agents] killed after {timeout}s\n")
            code = TIMEOUT_CODE
    return {**res, "code": code, "seconds": round(time.monotonic() - began, 1)}


def reply(job: dict) -> str:
    """The plain answer of a finished `"tools": false` job, read from its log: opencode's text parts (its JSON
    events), every other backend's whole output. "" when the model said nothing."""
    text = Path(job["log"]).read_text(encoding="utf-8", errors="replace")
    if job["backend"] != "opencode":
        return text.strip()
    parts = []
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "text":
            parts.append((event.get("part") or {}).get("text") or "")
    return "".join(parts).strip()


def worktree_changes(repo: str) -> set[str]:
    r = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=repo, capture_output=True,
                       text=True, encoding="utf-8")
    lines = {l for l in r.stdout.splitlines() if l.strip()}
    return {l for l in lines if not l[3:].strip('"').startswith(IGNORED_CHANGES)}


def batch(api, jobs: list[dict], parallel: int, check_clean: str | None = None) -> tuple[list[dict], list[str]]:
    """Run jobs in parallel. Returns the results and the working-tree changes the agents left in check_clean."""
    for j in jobs:
        timeout_of(j)
    before = worktree_changes(check_clean) if check_clean else set()
    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        results = list(pool.map(lambda j: call(api, j), jobs))
    left = sorted(worktree_changes(check_clean) - before) if check_clean else []
    return results, left
