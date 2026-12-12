"""Run coding agents (claude, codex, opencode) non-interactively: one call, or a parallel batch.

    python _echo/echo.py run agents call --backend B --model M [--effort E] --prompt-file P [--message TEXT]
                                         [--cwd DIR] [--timeout SEC] [--log FILE]
    python _echo/echo.py run agents batch JOBS.json [--parallel N] [--check-clean DIR]

A job is a dict with the call's fields: backend, model, effort, prompt_file, message, cwd, timeout, log; for
sessions also session (start a new session with this id) or resume (continue that session with the message only);
`"tools": false` for a plain answer with no tools (claude: none; codex: read-only sandbox; opencode and script: as
usual, so give them an empty cwd); `reply(job)` reads that answer from the log (opencode: `--format json`, its text
parts only, without the terminal's banner and tool lines).
`job`: what the run is for, set as ECHO_AGENT_JOB for the agent's hooks (the catalog's print echo's index into
its context): `task` for a runner task session (the index), `tool` for a helper call (nothing); default `tool`,
and always `tool` with `"tools": false`. Claude Code's hook prints the index. opencode has no command hooks, and
Codex runs a project's hooks only once a person trusted them, so a new `task` on either gets the index on top of
its prompt (ECHO_AGENT_INDEX=prompt: a hook that does run then skips the start and prints after a compaction); an
index that cannot be made is said in the job's log. CLAUDE_PROJECT_DIR of the session that started echo is not
passed on: the agent's hooks find the project from their own.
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
- script: `python M` (M = a .py path), prompt + message on stdin, ECHO_AGENT_SESSION / ECHO_AGENT_RESUME set: a
  project's own agent wrapper, or a stand-in for tests.
Sessions (resume, the chat file): every backend. claude, opencode and script take the id given at start; codex
picks its own and prints it in the log (`session_of`). Chat: claude's and codex's JSONL transcripts; the log for
opencode (its chat is in its database, where `running_command` looks) and script.
A CLI not on PATH is also looked for where its desktop app puts it on Windows.
"""
import argparse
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
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKENDS = ("claude", "codex", "opencode", "script")
LOCAL = ("ollama", "lmstudio")  # codex's local providers: a model `ollama/NAME` runs on the machine
SESSION_BACKENDS = BACKENDS
TIMEOUT_CODE, MISSING_CODE = 124, 127
JOB_ENV, JOBS = "ECHO_AGENT_JOB", ("task", "tool")
INDEX_ENV, PROMPT_INDEX = "ECHO_AGENT_INDEX", ("codex", "opencode")  # backends whose task prompt carries the index
HERE = Path(__file__).resolve().parent
IGNORED_CHANGES = ("_echo/hits.jsonl", "_echo/hits/")  # echo's own usage stats, written by any agent that loads knowledge


def job_kind(job: dict) -> str:
    """`task` (a runner task session) or `tool` (a helper call)."""
    kind = job.get("job") or "tool"
    if kind not in JOBS:
        raise ValueError(f"job {kind!r}: expected one of {', '.join(JOBS)}")
    return "tool" if job.get("tools") is False else kind


def prompt_index(job: dict) -> tuple[str, str]:
    """For a new `task` on a backend in PROMPT_INDEX: (echo's index, ""), or ("", why it could not be made).
    ("", "") for any other job, and where echo is not installed next to this script."""
    if job["backend"] not in PROMPT_INDEX or job.get("resume") or job_kind(job) != "task":
        return "", ""
    echo = HERE.parent / "echo.py"
    if not echo.exists():
        return "", ""
    root = job.get("env", {}).get("ECHO_ROOT") or job.get("cwd") or os.getcwd()
    env = {k: v for k, v in os.environ.items() if k != INDEX_ENV} | {JOB_ENV: "task", "PYTHONIOENCODING": "utf-8"}
    try:
        r = subprocess.run([sys.executable, str(echo), "--root", str(root), "run", "catalog", "hook", "session"],
                           input="", capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
                           timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return "", str(e)
    if r.returncode != 0 or not r.stdout.strip():
        return "", (r.stderr or r.stdout).strip()[-500:] or f"exit {r.returncode}, nothing printed"
    return r.stdout.strip(), ""


def command(job: dict, head: str | None = None) -> tuple[list[str], str | None]:
    """The CLI argv and its stdin text for a job. `head`: echo's index for the top of the prompt (None: made here
    by `prompt_index`)."""
    backend, model, effort = job["backend"], job["model"], job.get("effort")
    message = job.get("message") or ""
    head = prompt_index(job)[0] if head is None else head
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
        return [sys.executable, model], stdin
    raise ValueError(f"unknown backend {backend!r}, expected one of {', '.join(BACKENDS)}")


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


SPEND_KEYS = ("input", "output", "reasoning", "cache_read", "cache_write")


def spend(backend: str, session: str | None, chat: Path | str | None, since: str, until: str | None = None) -> dict | None:
    """What the session spent between `since` and `until` (ISO times; until: now): {input, output, reasoning,
    cache_read, cache_write, messages, cost}; cost is None when the agent reports none (claude's transcript holds
    no cost). From claude's transcript (each message's usage once: a message is written again per content block),
    codex's (each turn's `last_token_usage`; its input counts the cached part, which goes to cache_read) or
    opencode's database. None for script, or when the source is missing."""
    t0 = datetime.fromisoformat(since)
    t1 = datetime.fromisoformat(until) if until else datetime.now(timezone.utc)
    out = dict.fromkeys(SPEND_KEYS, 0) | {"messages": 0, "cost": None}
    if backend == "opencode" and session:
        db = opencode_db()
        if not db.exists():
            return None
        try:
            c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
            try:
                rows = c.execute("SELECT data FROM session_message WHERE session_id=? AND type='assistant' AND "
                                 "time_created>=? AND time_created<=?",
                                 (session, int(t0.timestamp() * 1000), int(t1.timestamp() * 1000))).fetchall()
            finally:
                c.close()
        except sqlite3.Error:
            return None
        for (data,) in rows:
            d = json.loads(data)
            tokens = d.get("tokens") or {}
            cache = tokens.get("cache") or {}
            for k, v in (("input", tokens.get("input")), ("output", tokens.get("output")),
                         ("reasoning", tokens.get("reasoning")), ("cache_read", cache.get("read")),
                         ("cache_write", cache.get("write"))):
                out[k] += v or 0
            if d.get("cost") is not None:
                out["cost"] = (out["cost"] or 0) + d["cost"]
            out["messages"] += 1
        return out
    if backend not in ("claude", "codex") or not chat or not Path(chat).exists():
        return None
    if backend == "codex":
        return codex_spend(Path(chat), t0, t1, out)
    seen: dict[str, dict] = {}
    for line in Path(chat).read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        msg = e.get("message") if isinstance(e, dict) and e.get("type") == "assistant" else None
        if not isinstance(msg, dict) or not msg.get("usage") or not e.get("timestamp"):
            continue
        if t0 <= datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")) <= t1:
            seen[msg.get("id") or str(len(seen))] = {**msg["usage"], "_cost": e.get("costUSD")}
    for u in seen.values():
        out["input"] += u.get("input_tokens") or 0
        out["output"] += u.get("output_tokens") or 0
        out["reasoning"] += (u.get("output_tokens_details") or {}).get("thinking_tokens") or 0
        out["cache_read"] += u.get("cache_read_input_tokens") or 0
        out["cache_write"] += u.get("cache_creation_input_tokens") or 0
        if u["_cost"] is not None:
            out["cost"] = (out["cost"] or 0) + u["_cost"]
    out["messages"] = len(seen)
    return out


def codex_spend(chat: Path, t0: datetime, t1: datetime, out: dict) -> dict:
    """The spend of codex's transcript between t0 and t1: a `token_count` event per turn."""
    for line in chat.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        payload = e.get("payload") if isinstance(e, dict) else None
        if not isinstance(payload, dict) or payload.get("type") != "token_count" or not e.get("timestamp"):
            continue
        u = (payload.get("info") or {}).get("last_token_usage")
        if not u or not t0 <= datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")) <= t1:
            continue
        cached = u.get("cached_input_tokens") or 0
        out["input"] += (u.get("input_tokens") or 0) - cached
        out["cache_read"] += cached
        out["cache_write"] += u.get("cache_write_input_tokens") or 0
        out["output"] += u.get("output_tokens") or 0
        out["reasoning"] += u.get("reasoning_output_tokens") or 0
        out["messages"] += 1
    return out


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


LIMIT_RE = re.compile(r"hit your (?:\w+[ -])?limit|usage limit|limit reached|rate.?limit|too many requests|\b429\b"
                      r"|quota|insufficient.balance|out of (?:credits|tokens)", re.I)
MONTHS = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                          "nov", "dec"))}


NETWORK_RE = re.compile(r"ECONNRESET|ECONNREFUSED|ETIMEDOUT|EAI_AGAIN|ENOTFOUND|EPIPE|socket hang up|fetch failed"
                        r"|connection (?:reset|refused|closed|error)|network error|timed? ?out|overloaded"
                        r"|\b(?:500|502|503|504|529)\b", re.I)


def network_error(text: str) -> bool:
    """The agent's output ends with a network error (connection reset, timeout, the provider's 5xx): the run broke,
    not the task."""
    return NETWORK_RE.search(text[-2000:]) is not None


def usage_limit(text: str, pause_minutes: float = 15, now: datetime | None = None) -> datetime | None:
    """When an agent's output ends with its account's usage limit: the time the limit resets (UTC), read from the
    message, else `pause_minutes` from now. None when the output says nothing about a limit. Messages: claude
    `You've hit your session limit · resets 2:40pm (Europe/Moscow)`, `... resets Dec 12, 2pm (...)`,
    `Claude AI usage limit reached|<epoch>`; codex `... try again in 1 hour 5 minutes` / `try again at 3:05 PM`;
    opencode: its provider's rate limit or quota error."""
    tail = text[-4000:]
    hit = None
    for hit in LIMIT_RE.finditer(tail):
        pass
    if hit is None:
        return None
    after = tail[hit.start():]
    now = now or datetime.now(timezone.utc)
    m = re.search(r"\|(\d{10})\b", after)
    if m:
        return datetime.fromtimestamp(int(m.group(1)), timezone.utc)
    m = re.search(r"in ((?:\d+\s*(?:days?|d|hours?|h|minutes?|mins?|m|seconds?|secs?|s)\b[\s,and]*)+)", after, re.I)
    if m:
        secs = {"d": 86400, "h": 3600, "m": 60, "s": 1}
        n = sum(int(v) * secs[u[0].lower()] for v, u in re.findall(r"(\d+)\s*([a-z]+)", m.group(1), re.I))
        return now + timedelta(seconds=n)
    m = re.search(r"(?:resets?|again) (?:at |on )?(?:([a-z]{3})[a-z]* (\d{1,2}),? (?:at )?)?(\d{1,2})(?::(\d{2}))?"
                  r"\s*([ap]\.?m\.?)?(?:\s*\(([^)]+)\))?", after, re.I)
    if m:
        mon, day, hour, minute, ampm, zone = m.groups()
        hour, minute = int(hour), int(minute or 0)
        if ampm:
            hour = hour % 12 + (12 if ampm[0].lower() == "p" else 0)
        tz = None
        if zone:
            try:
                from zoneinfo import ZoneInfo
                tz = ZoneInfo(zone.strip())
            except Exception:
                tz = None  # no tz database here (Windows without tzdata): the machine's own zone
        local = now.astimezone(tz) if tz else now.astimezone()
        if hour < 24 and minute < 60:
            at = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if mon and mon.lower() in MONTHS:
                at = at.replace(month=MONTHS[mon.lower()], day=int(day))
                if at <= local:
                    at = at.replace(year=at.year + 1)
            elif at <= local:
                at += timedelta(days=1)
            return at.astimezone(timezone.utc)
    return now + timedelta(minutes=pause_minutes)


APPX = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages"


def appx_roots(family: str) -> list[Path]:
    """The folders of the installed Store packages whose name starts with `family` (Windows): the WindowsApps folder
    itself cannot be listed, the user's package registry names them."""
    import winreg
    roots = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPX) as packages:
            for i in range(winreg.QueryInfoKey(packages)[0]):
                name = winreg.EnumKey(packages, i)
                if name.startswith(family + "_"):
                    with winreg.OpenKey(packages, name) as package:
                        roots.append(Path(winreg.QueryValueEx(package, "PackageRootFolder")[0]))
    except OSError:
        return []
    return roots


def find_exe(name: str) -> str | None:
    """The CLI's path: on PATH, else the newest of where the codex or opencode desktop app keeps it on Windows (the
    codex app updates its own copy in its Store package; an older copy may stay in LOCALAPPDATA)."""
    exe = shutil.which(name)
    if exe or os.name != "nt":
        return exe
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    found = []
    if name == "codex":
        found = glob.glob(str(local / "OpenAI" / "Codex" / "bin" / "*" / "codex.exe"))
        found += [str(p) for r in appx_roots("OpenAI.Codex") if (p := r / "app" / "resources" / "codex.exe").exists()]
    elif name == "opencode":
        found = glob.glob(str(local / "Programs" / "ai.opencode.desktop" / "resources" / "opencode-cli.exe"))
    return max(found, key=os.path.getmtime) if found else None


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


def start(job: dict, out) -> subprocess.Popen | None:
    """Starts the job's agent writing to the open file `out`; None when its CLI is not found (said in `out`).
    `env` in the job adds environment variables."""
    head, why = prompt_index(job)
    if why:
        out.write(f"[agents] echo's index is not in the prompt: {why}\n")
        out.flush()
    argv, stdin = command(job, head)
    exe = find_exe(argv[0])
    if exe is None:
        out.write(f"{argv[0]}: command not found\n")
        out.flush()
        return None
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_PROJECT_DIR", INDEX_ENV)}
    env.update({"ECHO_AGENT_SESSION": job.get("session") or "", "ECHO_AGENT_RESUME": job.get("resume") or "",
                **job.get("env", {}), JOB_ENV: job_kind(job), **({INDEX_ENV: "prompt"} if head else {})})
    p = subprocess.Popen([exe, *argv[1:]], cwd=job.get("cwd") or None, stdout=out, stderr=subprocess.STDOUT,
                         stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL, env=env,
                         text=True, encoding="utf-8", errors="replace", start_new_session=os.name != "nt")
    if stdin is not None:
        try:
            p.stdin.write(stdin)
            p.stdin.close()
        except OSError:
            pass
    return p


def call(job: dict) -> dict:
    """Run one job to the end or its timeout. Returns {"id", "code", "seconds", "log"}."""
    timeout = timeout_of(job)
    log = Path(job["log"]) if job.get("log") else Path(os.devnull)
    if job.get("log"):
        log.parent.mkdir(parents=True, exist_ok=True)
    res = {"id": job.get("id", ""), "log": str(log), "seconds": 0.0}
    began = time.monotonic()
    with open(log, "w", encoding="utf-8", errors="replace") as out:
        p = start(job, out)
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


def batch(jobs: list[dict], parallel: int, check_clean: str | None = None) -> tuple[list[dict], list[str]]:
    """Run jobs in parallel. Returns the results and the working-tree changes the agents left in check_clean."""
    for j in jobs:
        timeout_of(j)
    before = worktree_changes(check_clean) if check_clean else set()
    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        results = list(pool.map(call, jobs))
    left = sorted(worktree_changes(check_clean) - before) if check_clean else []
    return results, left


def _job_from_args(a) -> dict:
    return {"backend": a.backend, "model": a.model, "effort": a.effort, "prompt_file": a.prompt_file,
            "message": a.message, "cwd": a.cwd, "timeout": a.timeout, "log": a.log}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="agents")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("call", help="run one agent")
    c.add_argument("--backend", required=True, choices=BACKENDS)
    c.add_argument("--model", required=True)
    c.add_argument("--effort")
    c.add_argument("--prompt-file", required=True)
    c.add_argument("--message", default="")
    c.add_argument("--cwd")
    c.add_argument("--timeout", type=float)
    c.add_argument("--log")
    b = sub.add_parser("batch", help="run a JSON list of jobs in parallel")
    b.add_argument("jobs")
    b.add_argument("--parallel", type=int, default=4)
    b.add_argument("--check-clean", metavar="DIR")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "call":
            r = call(_job_from_args(a))
            print(json.dumps(r))
            return r["code"]
        results, left = batch(json.loads(Path(a.jobs).read_text(encoding="utf-8")), a.parallel, a.check_clean)
    except ValueError as e:
        print(f"agents: {e}", file=sys.stderr)
        return 2
    print(json.dumps(results, indent=1))
    if left:
        print("agents changed the working tree:\n" + "\n".join(left), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
