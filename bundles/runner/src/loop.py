"""The runner's loop: one process watches every agent and every `finish` it started; all its state is in the tasks
store (tasks' `runs`), so a restart continues the same sessions.

A task type's steps are the command its unit contributes to `tasks:types` (`<unit> <command> prepare|finish`, the
payload on stdin), run on the set the task's chain was released on (`Store.chain_build`), as is the task's agent: a
chain runs on one set from its release to its end, whatever the clone moved to meanwhile. Outside a chain: the
runner's own set."""
import json
import os
import random
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from echo_ext.agents import client
from echo_ext.problems import problems
from echo_ext.studio.beacon import Beacon
from echo_ext.tasks.events import move
from echo_ext.tasks.runs import CLIENT_WAITS, Runs, ago
from echo_ext.tasks.store import (POOL, RUN_ENV, SCOPE_ENV, Store, TaskError, now, priority_of, priority_weight,
                                  selection)

from .services import Services

WAITS = "(the task waits"  # in the problem of a task that has no model: closed when it has one
CLIENT = "python _echo/client/echo.py"
MESSAGES = {
    "restarted": "Your previous run stopped unfinished (the runner restarted). Look at what was done and continue "
                 "the task.",
    "stuck": ("Nothing happened in your session for a long time ({why}). It was stopped after {minutes:.0f} min. "
              "{hung}\n\nRunning it again as it is will hang again. Tests are run only with `{client} tests run --id ID` "
              "(bounded by test_timeout). Continue the task."),
    "unfinished": "The task is still in work. Finish it and move it to done, or to blocked with the reason.",
    "limited": "Your previous run stopped: the agent hit its usage limit, which has reset now. Continue the task.",
    "network": "Your previous run stopped on a network error. Look at what was done and continue the task.",
    "repeat": "The task has new notes:\n\n{notes}\n\nContinue the task; move it to done again when it is done.",
}


@dataclass
class Active:
    rid: int
    task: int
    proc: subprocess.Popen
    job: dict
    output: Path
    prepared: dict
    announced: dict | None = None
    handed: float | None = None  # when the runner saw the agent hand the task in
    row_file: tuple[int, int] | None = None  # the last client output file's (mtime_ns, size)
    row: dict | None = None
    stuck_at: float = 0.0  # when `stuck` was checked last


@dataclass
class Stuck:
    """Why a session was stopped: its note, how long it ran, the command that exceeded the limit (or was still
    running in the inactivity branch), and the last running command when it differs."""
    why: str
    minutes: float
    command: str | None = None
    last: str | None = None


@dataclass
class Finishing:
    """A task type's `finish`, running in the background after its session ended (tests, a PR: minutes)."""
    rid: int
    task: int
    code: int | None  # the session's exit code
    proc: subprocess.Popen
    out: object
    log: Path
    began: float = field(default_factory=time.time)


def ttl_of(task: dict, chosen: dict, cfg: dict) -> str:
    """The session's prompt-cache TTL: `prepare`'s `ttl`, else the task's field, else the runner's setting."""
    return str(chosen.get("ttl") or task["fields"].get("ttl") or cfg["ttl"])


def seconds(ttl: str) -> float:
    """"5m" / "1h" / "90s" / a number of seconds."""
    ttl = ttl.strip().lower()
    unit = {"s": 1, "m": 60, "h": 3600}.get(ttl[-1:])
    try:
        return float(ttl[:-1]) * unit if unit else float(ttl)
    except ValueError:
        return 3600.0


def default_input(task: dict) -> str:
    tid = task["id"]
    run = f"{CLIENT} tasks"
    return (f"You work on task #{tid} of echo's task system: `{run} show {tid}` (as of now below).\n"
            f"When it is done: write what was done into the task, `{run} section {tid} result \"...\"`, then "
            f"`{run} move {tid} done`. When you cannot go on: `{run} move {tid} blocked --reason \"...\"`. "
            f"Found something outside the task: where it goes is in the tasks knowledge, "
            f"`{CLIENT} catalog prompt --area tasks`.\n\n"
            + json.dumps({k: task[k] for k in ("id", "type", "title", "labels", "areas", "deps", "fields", "sections")},
                         ensure_ascii=False, indent=1))


def new_notes(store: Store, task: dict, since: str | None) -> str:
    """The task's sections set, or opened by a move, after `since`."""
    if since is None:
        return ""
    log = [e for e in store.log(task["id"]) if e["time"] >= since]
    set_names = {e["name"] for e in log if e["event"] == "section_set"}
    reached = {e["new"] for e in log if e["event"] == "moved"} | {"done" for e in log if e["event"] == "handed_in"}
    parts = [f"## {s['name']}\n{s['text'].rstrip()}" for s in task["sections"]
             if s["name"] in set_names or s["opens_at"] in reached]
    return "\n\n".join(parts)


def pick_ready(ready: list[dict], rng: random.Random) -> dict:
    """The ready task for a free place. A priority level is drawn at random, each weighing 1.5 ** priority however
    many tasks it holds (so a lone urgent task does not fade in a long queue); of the level the first of `ready`
    (the lowest id) goes. A higher level is taken more often, none starves."""
    levels = sorted({priority_of(t["fields"]) for t in ready})
    level = rng.choices(levels, weights=[priority_weight(p) for p in levels])[0]
    return next(t for t in ready if priority_of(t["fields"]) == level)


def same_filters(left: dict, right: dict) -> bool:
    """Instance tags are a conjunction, so reordering them keeps the session."""
    return (left.get("model_tag") == right.get("model_tag") and
            set(left.get("agent_tags", [])) == set(right.get("agent_tags", [])))


def prepared_filters(requested: dict, chosen: dict, mechanical_tag: str | None) -> dict:
    """A model step may only narrow the task's selection. A declared script has its own tag."""
    extra = selection(chosen, required=False)
    if chosen.get("mechanical") is True:
        if not mechanical_tag or extra != {"agent_tags": [mechanical_tag]}:
            raise TaskError("mechanical step must use only the type's declared mechanical_tag, without a model")
        return extra
    if "model_tag" in extra and extra["model_tag"] != requested.get("model_tag"):
        raise TaskError("prepare cannot change the task's model_tag")
    tags = list(dict.fromkeys([*requested["agent_tags"], *extra.get("agent_tags", [])]))
    return selection({**requested, "agent_tags": tags})


def read_client(path: Path) -> dict:
    """The last complete line is either the running session or the final client result."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    for line in reversed(lines):
        try:
            row = json.loads(line)
            if isinstance(row, dict) and "instance" in row:
                return row
        except ValueError:
            continue
    return {}


SHELL_TOOLS = frozenset({"bash", "shell", "shell_command", "exec_command", "local_shell_call",
                         "run_shell_command", "powershell", "cmd", "sh"})
COMMAND_CHARS = 1000
PROCESS_RUNNING = re.compile(r"Process running with session ID\s+([A-Za-z0-9_-]+)", re.IGNORECASE)
CODEX_EXITED = re.compile(r"Process\s+(?:exited|terminated|killed|cancelled|canceled|stopped)\b", re.IGNORECASE)
CODEX_PROCESS_TOOLS = frozenset({"exec_command", "write_stdin"})
STOP_TOOLS = frozenset({"taskstop", "task_stop", "task-stop", "killshell", "kill_shell", "kill_bash", "killbash"})
BACKGROUND_ID = (
    re.compile(r"background[^\n]{0,60}?\b(?:ID|Id|id)\b\s*[:=]\s*[\"']?([A-Za-z0-9_-]+)", re.IGNORECASE),
    re.compile(r"\b(?:task_id|taskId|shell_id|shellId|backgroundTaskId|background_task_id)\b[\"']?\s*[:=]\s*[\"']?"
               r"([A-Za-z0-9_-]+)", re.IGNORECASE),
    re.compile(r"\b(?:task|shell)\s+(?:ID|Id|id)\s*[:=]\s*[\"']?([A-Za-z0-9_-]+)", re.IGNORECASE),
    re.compile(r"<(?:task|shell)_id>\s*([A-Za-z0-9_-]+)\s*</(?:task|shell)_id>", re.IGNORECASE),
)
TASK_STATUS = re.compile(
    r"(?:<status>\s*([A-Za-z_-]+)\s*</status>|(?:^|[{,:])\s*\"status\"\s*:\s*\"([A-Za-z_-]+)\"|"
    r"(?<![A-Za-z_])status\s*[:=]\s*[\"']?([A-Za-z_-]+))", re.IGNORECASE | re.MULTILINE)
TASK_RUNNING_STATES = frozenset({"running", "in_progress", "pending", "started", "active", "timeout"})
TASK_DONE_STATES = frozenset({"completed", "complete", "success", "succeeded", "failed", "error", "cancelled",
                              "canceled", "killed", "stopped", "terminated", "exited", "done"})
TASK_DONE_TEXT = re.compile(
    r"(?im)^\s*(?:status\s*[:=]\s*)?(?:completed|complete|failed|error|cancelled|canceled|killed|terminated|"
    r"stopped|exited|interrupted|aborted)\b|\b(?:task|command|process|background task)\s+(?:has\s+)?(?:completed|"
    r"finished|failed|exited|cancelled|canceled|killed|terminated|stopped|was\s+(?:cancelled|canceled|killed|"
    r"terminated|stopped|interrupted|aborted))\b|exit[ _]?code\s*[:=]?\s*-?\d+")
TASK_RUNNING_TEXT = re.compile(
    r"\b(?:still running|is running|task is running|process is running|running in background|retrieval_status[^\n]*"
    r"timeout)\b", re.IGNORECASE)
CALL_KINDS = ("function_call", "custom_tool_call", "local_shell_call")
OUTPUT_KINDS = tuple(kind + "_output" for kind in CALL_KINDS)


@dataclass
class PendingCall:
    """A tool call still unanswered in the active turn of a native transcript."""
    key: str
    timestamp: str | None
    command: str | None
    session: str | None = None
    tool: str | None = None
    run_in_background: bool = False
    background: bool = False  # a Codex/Claude background process still running between polls


def parsed_time(value: str | None) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def before(timestamp: str | None, started: str | None) -> bool:
    """Whether `timestamp` is earlier than the run's start (a call left from a previous run of the same session)."""
    left, right = parsed_time(timestamp), parsed_time(started)
    return left is not None and right is not None and left < right


def command_text(name, args) -> str | None:
    """The shell command of a tool call, when its tool and arguments show one."""
    if isinstance(args, str):
        raw = args.strip()
        try:
            args = json.loads(raw)
        except ValueError:
            return raw[:COMMAND_CHARS] if raw and str(name or "").lower() in SHELL_TOOLS else None
    if not isinstance(args, dict):
        return None
    for key in ("command", "cmd", "script"):
        value = args.get(key)
        if isinstance(value, list):
            value = " ".join(str(v) for v in value)
        if isinstance(value, str) and value.strip():
            return value.strip()[:COMMAND_CHARS]
    return None


def parsed_args(args) -> dict | None:
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return None
    return args if isinstance(args, dict) else None


def session_arg(args) -> str | None:
    args = parsed_args(args)
    if args is None:
        return None
    for key in ("session_id", "sessionId", "session", "task_id", "taskId", "shell_id", "shellId",
                "background_task_id", "backgroundTaskId"):
        value = args.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
            return str(value)
    return None


def output_text(output) -> str:
    if isinstance(output, str):
        return output
    if output is None:
        return ""
    try:
        return json.dumps(output, ensure_ascii=False)
    except TypeError:
        return str(output)


def result_text(output) -> str:
    if isinstance(output, list):
        parts = []
        for part in output:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
            else:
                parts.append(output_text(part))
        return "\n".join(parts)
    if isinstance(output, dict) and isinstance(output.get("text"), str):
        return output["text"]
    return output_text(output)


def background_id(text: str) -> str | None:
    for pattern in BACKGROUND_ID:
        match = pattern.search(text)
        if match:
            return match.group(1)
    return None


def codex_status(tool: str | None, text: str) -> tuple[str, str | None] | None:
    """The Codex exec_command/write_stdin status header, before its Output body."""
    if str(tool or "").lower() not in CODEX_PROCESS_TOOLS:
        return None
    header = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == "Output" or stripped.startswith("Output:"):
            break
        header.append(line)
    head = "\n".join(header)
    if CODEX_EXITED.search(head):
        return "exited", None
    running = PROCESS_RUNNING.search(head)
    return ("running", running.group(1)) if running else None


def task_status(text: str) -> str | None:
    """Whether a Claude TaskOutput result reports its background task still running or finished."""
    match = TASK_STATUS.search(text)
    if match:
        state = next((value for value in match.groups() if value), "").lower()
        if state in TASK_RUNNING_STATES:
            return "running"
        if state in TASK_DONE_STATES:
            return "done"
    if TASK_DONE_TEXT.search(text):
        return "done"
    if TASK_RUNNING_TEXT.search(text):
        return "running"
    return None


def turn_boundary(entry: dict) -> bool:
    """Whether a native transcript line starts a new user turn (so pending calls of the old turn are aborted)."""
    if entry.get("type") == "user":
        message = entry.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str):
            return bool(content.strip())
        if isinstance(content, list):
            return any(isinstance(part, dict) and part.get("type") != "tool_result" for part in content)
    elif entry.get("type") == "response_item":
        payload = entry.get("payload")
        return (isinstance(payload, dict) and payload.get("type") == "message"
                and payload.get("role") == "user")
    elif entry.get("type") == "event_msg":
        payload = entry.get("payload")
        return isinstance(payload, dict) and payload.get("type") in ("user_message", "task_started", "turn_started")
    return False


def reverse_lines(path: Path, block: int = 64 * 1024):
    with path.open("rb") as stream:
        stream.seek(0, os.SEEK_END)
        pos, tail = stream.tell(), b""
        while pos > 0:
            size = min(block, pos)
            pos -= size
            stream.seek(pos)
            lines = (stream.read(size) + tail).split(b"\n")
            tail = lines.pop(0)
            yield from reversed(lines)
        if tail:
            yield tail


def active_turn_entries(path: Path) -> list[dict]:
    """The JSON lines from the last user turn boundary to the end of the transcript."""
    found = []
    for raw in reverse_lines(path):
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        found.append(entry)
        if turn_boundary(entry):
            break
    found.reverse()
    return found


def pending_calls(transcript: Path | None) -> list[PendingCall] | None:
    """Pending tool calls of the active turn, matched by call ID; None when the transcript cannot be read."""
    if transcript is None:
        return None
    try:
        entries = active_turn_entries(transcript)
    except OSError:
        return None
    pending: dict[str, PendingCall] = {}
    processes: dict[str, tuple[str | None, str | None]] = {}  # Codex session ID -> (command, started)

    def result(key: str, output, timestamp: str | None) -> None:
        call = pending.pop(key, None)
        if call is None:
            return
        text = result_text(output)
        tool = (call.tool or "").lower()
        if tool in CODEX_PROCESS_TOOLS:
            status = codex_status(call.tool, text)
            if status:
                state, session = status
                if state == "exited":
                    if call.session:
                        processes.pop(call.session, None)
                elif call.command and session not in processes:
                    processes[session] = (call.command, call.timestamp or timestamp)
                elif call.command:
                    old_command, old_started = processes[session]
                    processes[session] = (call.command or old_command, old_started or call.timestamp or timestamp)
            return
        if tool in STOP_TOOLS:
            if call.session:
                processes.pop(call.session, None)
            return
        if tool.startswith("taskoutput") or tool.startswith("task_output"):
            if call.session and task_status(text) == "done":
                processes.pop(call.session, None)
            return
        if call.run_in_background and call.command:
            task = background_id(text)
            if task and task not in processes:
                processes[task] = (call.command, call.timestamp or timestamp)

    def aborted(entry: dict) -> bool:
        if entry.get("type") != "event_msg":
            return False
        payload = entry.get("payload")
        return isinstance(payload, dict) and payload.get("type") in ("turn_aborted", "turn_canceled",
                                                                     "turn_failed")

    for entry in entries:
        if aborted(entry):
            pending.clear()
            processes.clear()
            continue
        if entry.get("type") in ("assistant", "user"):
            message = entry.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "tool_use" and part.get("id"):
                    key = str(part["id"])
                    args = part.get("input")
                    tool = str(part.get("name") or "")
                    session = session_arg(args)
                    command = command_text(tool, args)
                    timestamp = entry.get("timestamp")
                    if command is None and session in processes and tool.lower() not in STOP_TOOLS:
                        command, started = processes[session]
                        timestamp = started or timestamp
                    args_dict = parsed_args(args)
                    flag = args_dict.get("run_in_background") if args_dict else None
                    detached = flag is True or (isinstance(flag, str) and flag.lower() == "true")
                    pending[key] = PendingCall(key, timestamp, command, session, tool, detached)
                elif part.get("type") == "tool_result" and part.get("tool_use_id"):
                    result(str(part["tool_use_id"]), part.get("content"), entry.get("timestamp"))
        elif entry.get("type") == "response_item":
            item = entry.get("payload")
            if not isinstance(item, dict):
                continue
            kind = item.get("type")
            timestamp = entry.get("timestamp")
            if kind in CALL_KINDS and (item.get("call_id") or item.get("id")):
                key = str(item.get("call_id") or item.get("id"))
                args = item.get("arguments", item.get("input", item.get("action")))
                tool = str(item.get("name") or kind)
                command = command_text(tool, args)
                session = session_arg(args)
                if command is None and session in processes and tool.lower() not in STOP_TOOLS:
                    command, started = processes[session]
                    timestamp = started or timestamp
                pending[key] = PendingCall(key, timestamp, command, session, tool)
            elif kind in OUTPUT_KINDS and item.get("call_id"):
                result(str(item["call_id"]), item.get("output", item.get("result")), timestamp)
    calls = list(pending.values())
    represented = {call.session for call in calls if call.session and call.command}
    for session, (command, started) in processes.items():
        if session not in represented:
            calls.append(PendingCall(f"process:{session}", started, command, session, background=True))
    calls.sort(key=lambda call: call.timestamp or "")
    return calls


def pending_command(transcript: Path | None) -> str | None:
    """The last command still running in a native transcript; None when the transcript does not show one."""
    calls = pending_calls(transcript)
    if not calls:
        return None
    return next((call.command for call in reversed(calls) if call.command), None)


def command_block(command: str) -> str:
    return "\n".join("    " + line for line in command.splitlines())


def hung_text(command: str | None, last: str | None = None) -> str:
    if command and last and last != command:
        return (f"The command that exceeded the limit was:\n\n{command_block(command)}\n\n"
                f"The last command still running was:\n\n{command_block(last)}")
    if command or last:
        return f"The last command still running was:\n\n{command_block(command or last)}"
    return "The transcript does not show which command was still running."


def stuck_message(stuck: Stuck) -> str:
    return MESSAGES["stuck"].format(why=stuck.why, minutes=stuck.minutes,
                                    hung=hung_text(stuck.command, stuck.last), client=CLIENT)


PIN_FROM = re.compile(r"^(release:[0-9]+\.[0-9]+\.[0-9]+|git:[^@\s]+@[0-9a-f]{40}(#[^\s]+)?)$")
PIN_UNIT = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
PIN_HASH = re.compile(r"^[0-9a-f]{64}$")


def _apis(doc: dict, what: str) -> dict[str, int]:
    """Unit and api of a set document; ValueError when it is not one."""
    if not isinstance(doc, dict):
        raise ValueError(f"{what} is not a JSON object")
    core, units = doc.get("core"), doc.get("units")
    if not isinstance(core, dict) or not isinstance(units, dict):
        raise ValueError(f"{what} has no core and units")
    out = {}
    for name, entry in [("core", core), *units.items()]:
        if not isinstance(entry, dict):
            raise ValueError(f"{what}: {name} is not an entry")
        api = entry.get("api")
        if isinstance(api, bool) or not isinstance(api, int) or api < 1:
            raise ValueError(f"{what}: {name} has no api")
        out[name] = api
    return out


def _pin_apis(doc: dict, what: str) -> dict[str, int]:
    """Unit and api of a branch pin, validated against the pin schema; ValueError when it is not a pin."""
    if not isinstance(doc, dict):
        raise ValueError(f"{what} is not a JSON object")
    required = {"client", "set", "core", "units"}
    if set(doc) != required:
        missing = sorted(required - set(doc))
        extra = sorted(set(doc) - required)
        bits = ([f"missing {', '.join(missing)}"] if missing else []) \
            + ([f"unknown {', '.join(extra)}"] if extra else [])
        raise ValueError(f"{what}: not a pin ({'; '.join(bits)})")
    client, set_value = doc["client"], doc["set"]
    if isinstance(client, bool) or not isinstance(client, int) or client < 1:
        raise ValueError(f"{what}: client must be a positive integer")
    if isinstance(set_value, bool) or not isinstance(set_value, int) or set_value != 1:
        raise ValueError(f"{what}: set must be 1")

    def entry(name, value) -> int:
        if not isinstance(value, dict):
            raise ValueError(f"{what}: {name} is not an entry")
        keys = {"from", "api", "hash"}
        if set(value) != keys:
            raise ValueError(f"{what}: {name} entry needs from, api and hash")
        src, api, digest = value["from"], value["api"], value["hash"]
        if not isinstance(src, str) or not PIN_FROM.fullmatch(src):
            raise ValueError(f"{what}: {name} has no valid from")
        if isinstance(api, bool) or not isinstance(api, int) or api < 1:
            raise ValueError(f"{what}: {name} has no api")
        if not isinstance(digest, str) or not PIN_HASH.fullmatch(digest):
            raise ValueError(f"{what}: {name} has no valid hash")
        return api

    out = {"core": entry("core", doc["core"])}
    units = doc["units"]
    if not isinstance(units, dict):
        raise ValueError(f"{what}: units is not an object")
    for name, value in units.items():
        if not isinstance(name, str) or not PIN_UNIT.fullmatch(name):
            raise ValueError(f"{what}: {name!r} is not a unit name")
        out[name] = entry(name, value)
    return out


class Runner:
    def __init__(self, api, store: Store, cfg: dict, out=sys.stdout, rng: random.Random | None = None):
        self.api, self.store, self.cfg, self.out = api, store, cfg, out
        self.root = api.project.root
        self.runs = Runs(store)
        self.rng = rng or random.Random()  # which ready task a free place goes to (tests give a seeded one)
        self.logs = api.store("logs").path
        self.logs.mkdir(parents=True, exist_ok=True)
        self.active: dict[int, Active] = {}
        self.finishing: dict[int, Finishing] = {}  # run -> its `finish`
        self.pending: list[tuple[int, str]] = []  # (task, message): sessions to continue
        self.waiting: dict[int, tuple[str, float]] = {}  # task -> (why its prepare asked to wait, when)
        self.retries: dict[int, int] = {}  # task -> network errors in a row
        self.excluded: dict[int, str] = {}  # task -> why it waits for an exclusion key (said once in the log)
        self.unchecked: dict[int, str] = {}  # task -> why its branch pin was not checked (said once in the log)
        self.pending_finishes: dict[int, tuple[int, int | None]] = {}  # run -> (task, exit code of its session)
        self.prepared: dict[int, dict] = {}  # never persist the environment a step supplied
        self.deadlines: dict[int, float] = {}  # broker free_at, or the next check if unknown
        self.last_prune = 0.0
        self.started = None
        self.services = Services(api, self.logs, self.event)

    def say(self, text: str) -> None:
        print(f"{datetime.now().strftime('%H:%M:%S')} {text}", file=self.out, flush=True)

    def event(self, event: str, task=None, run=None, **data) -> None:
        self.runs.event(event, task, run, **data)
        extra = " ".join(f"{k}={v}" for k, v in data.items() if v not in (None, ""))
        self.say(f"{event}" + (f" #{task}" if task else "") + (f" run {run}" if run else "") + (f" {extra}" if extra else ""))

    # --- type steps ---

    def step_of(self, task: dict) -> tuple[str, str] | None:
        """(unit, command) that runs the type's steps; None for a type with no steps."""
        ref = self.store.workflow.types.get(task["type"])
        return tuple(ref.split(":", 1)) if ref else None

    def chain_branch(self, root: int) -> str | None:
        """The chain root's branch: its own field `chain`, else along its merge lineage within the chain (as
        `tasks status` reads the unit's branch), never an arbitrary dependency's branch."""
        members = self.store.members(root)
        tasks = {tid: self.store.get(tid) for tid in members}
        task = tasks.get(root)
        merge_fields = self.store.workflow.status_merge_fields or ("merge",)
        seen = set()
        while task is not None and task["id"] not in seen:
            seen.add(task["id"])
            chain = task["fields"].get("chain")
            if isinstance(chain, str) and chain.strip():
                return chain.strip()
            ref = next((task["fields"].get(name) for name in merge_fields if task["fields"].get(name)), None)
            task = (tasks.get(ref) if isinstance(ref, int) and not isinstance(ref, bool) else None)
        return None

    def is_ancestor(self, older: str, newer: str) -> bool:
        try:
            self.api.git("merge-base", "--is-ancestor", older, newer, cwd=self.root)
            return True
        except self.api.EchoError:
            return False

    def branch_ref(self, branch: str) -> str:
        """The commit the workflow uses for the chain's branch: the refreshed origin tip when the clone has a
        remote, except a local branch ahead of origin (local merge-dev commits); the local branch when there is no
        origin. An unavailable tip is refused, never a stale remote tracking ref."""
        if branch.startswith("-") or not self.api.git("check-ref-format", "--branch", branch, cwd=self.root,
                                                      check=False):
            raise ValueError(f"{branch!r} is not a branch name")
        local = self.api.git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", cwd=self.root, check=False)
        has_origin = "origin" in self.api.git("remote", cwd=self.root, check=False).split()
        if not has_origin:
            if local:
                return local
            raise ValueError(f"the branch {branch} is not in the clone")
        try:
            self.api.git("fetch", "-q", "origin", branch, cwd=self.root)
        except self.api.EchoError as e:
            error = (str(e).strip().splitlines() or ["fetch failed"])[0]
            raise ValueError(f"the branch {branch} cannot be fetched from origin ({error})")
        origin = self.api.git("rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}",
                              cwd=self.root, check=False)
        if origin and local:
            return local if self.is_ancestor(origin, local) else origin
        if origin:
            return origin
        if local:
            return local
        raise ValueError(f"the branch {branch} is not in origin or locally")

    def chain_hold(self, task: dict) -> str | None:
        """Why a chain task may not run on its chain's set now: the branch pin needs a newer core or unit api than
        the set the chain was released on. None when not behind, outside a chain, or not checked. A branch pin that
        cannot be read is not behind, with a journal event saying why it was not checked; a bad chain set is left
        to the task's existing set error path."""
        tid = task["id"]
        roots = self.store.chain_roots(tid)
        build = self.store.chain_build(tid) if roots else None
        if not roots or build is None:
            self.unchecked.pop(tid, None)
            return None
        root = roots[0]
        branch = self.chain_branch(root)
        if not branch:
            self.unchecked.pop(tid, None)
            return None
        try:
            text = Path(build).read_bytes().decode("utf-8")
            build_doc = json.loads(text)
            build_api = _apis(build_doc, f"the chain's set {build}")
            release = (build_doc.get("core") or {}).get("from") or str(build)
        except (OSError, UnicodeError, ValueError, TypeError, AttributeError):
            self.unchecked.pop(tid, None)
            return None
        try:
            ref = self.branch_ref(branch)
            try:
                blob = subprocess.run(["git", "-C", str(self.root), "show", f"{ref}:_echo/client/echo.pin"],
                                      capture_output=True)
            except OSError as e:
                raise ValueError(f"the branch {branch} has no readable _echo/client/echo.pin ({e})") from None
            if blob.returncode != 0:
                error = (blob.stderr.decode("utf-8", "replace").strip().splitlines() or ["git show failed"])[0]
                raise ValueError(f"the branch {branch} has no readable _echo/client/echo.pin ({error})")
            try:
                text = blob.stdout.decode("utf-8")
            except UnicodeDecodeError as e:
                raise ValueError(f"_echo/client/echo.pin on {branch} is not valid UTF-8: {e}") from None
            try:
                pin_doc = json.loads(text)
            except ValueError as e:
                raise ValueError(f"_echo/client/echo.pin on {branch} is not valid JSON: {e}") from None
            pin_api = _pin_apis(pin_doc, f"_echo/client/echo.pin on {branch}")
        except (ValueError, self.api.EchoError) as e:
            return self.not_checked(tid, str(e))
        self.unchecked.pop(tid, None)
        for name in ["core", *sorted(n for n in pin_api if n != "core")]:
            need, have = pin_api[name], build_api.get(name, 0)
            if need > have:
                return (f"chain #{root} runs on {release} but its branch needs {name} api {need} (has {have}): "
                        f"python _echo/client/echo.py tasks chain {root} build")
        return None

    def not_checked(self, tid: int, why: str) -> None:
        """Journal why a chain task's branch pin was not checked (once for the same reason); not behind."""
        text = f"not checked: {why}"
        if self.unchecked.get(tid) != text:
            self.unchecked[tid] = text
            self.event("build-unchecked", tid, why=text)
        return None

    def step(self, task: dict, step: str, payload: dict) -> tuple[int | None, str]:
        """`prepare` on the task's chain's set: (exit code, its answer or its error). A set that is gone fails it;
        a chain behind its branch's pin does not run it: (None, why it waits)."""
        held = self.chain_hold(task)
        current = self.store.get(task["id"])
        if current["status"] != "work" or task["id"] in self.store.suspended_tasks():
            return None, ""  # the task moved or its chain was suspended during the check
        if held:
            return None, held
        ref = self.step_of(task)
        if not ref:
            return 0, ""
        build = self.store.chain_build(task["id"])
        try:
            argv, env = self.api.command(*ref, [step], build), self.api.env(build)
        except self.api.EchoError as e:
            return 1, f"the chain's set cannot run: {e}"
        r = subprocess.run(argv, input=json.dumps(payload, ensure_ascii=False), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=self.root, env=env)
        return r.returncode, (r.stdout if r.returncode == 0 else r.stdout + r.stderr).strip()

    def step_failed(self, task: dict, step: str, out: str) -> bool:
        """A `prepare` / `finish` step of a task type that an echo unit delivers failed: echo's failure, recorded as
        such (a type of the project's own unit is the project's business). True when it was recorded."""
        ref = self.step_of(task)
        if not ref or ref[0] == "local":
            return False
        first = (out.strip().splitlines() or ["no output"])[0][:200]  # tells echo's bug from the environment's
        name = ":".join(ref)
        problems.add(self.api, f"task #{task['id']} ({task['type']}): the {step} step {name} failed ({first}): "
                               f"{out[-500:]}", source="runner", task=task["id"], echo=True,
                     kind=f"step-failed:{step}:{name}")
        return True

    def busy_tasks(self) -> set[int]:
        """Tasks with a session, a pending or a running `finish`: none of them runs again or lets its dependents go."""
        return ({a.task for a in self.active.values()} | {f.task for f in self.finishing.values()}
                | {tid for tid, _ in self.pending_finishes.values()})

    def block(self, tid: int, reason: str) -> None:
        try:
            if self.store.get(tid)["status"] == "repeat":
                move(self.store, tid, "work", "runner")
            move(self.store, tid, "blocked", reason)
        except TaskError as e:
            self.event("move-failed", tid, to="blocked", error=str(e))
        self.event("blocked", tid, reason=reason)

    # --- starting ---

    def launch(self, tid: int, message: str = "", resume: bool = False) -> bool:
        """Prepares and starts the task's agent; False when `prepare` asked to wait (nothing changed)."""
        self.deadlines.pop(tid, None)  # admission delay elapsed, prepare can set its own wait again
        task = self.store.get(tid)
        try:
            requested = selection(task["fields"])
        except TaskError as e:
            # Even a dynamic type has a default selection. Do not book a slot,
            # bind tests or call a helper until the task itself is runnable.
            text = f"task #{tid}: {e} {WAITS}; `{CLIENT} tasks show {tid}`)"
            if not any(p["task"] == tid and p["text"] == text for p in problems.items(self.api)):
                problems.add(self.api, text, source="runner", task=tid)
            return self.wait(tid, str(e))
        for p in problems.items(self.api):
            if p["task"] == tid and p["source"] == "runner" and WAITS in p["text"]:
                problems.close(self.api, [p["id"]])

        last = self.runs.last_run(tid)
        previous = self.runs.request(last)
        changed = "task_filters" in previous and not same_filters(previous["task_filters"], requested)
        prior = previous.get("filters", {})
        # A refusal before admission has no session, but still retries the same request.
        retry = bool(resume and prior and not changed and
                     prior.get("model_tag") == requested.get("model_tag") and
                     set(requested["agent_tags"]).issubset(prior["agent_tags"]))
        account_changed = previous.get("session_account_changed") and previous.get("account_recheck")
        going_on = bool(retry and last["session"] and not account_changed)
        if changed:
            self.event("selection-changed", tid, previous=previous["task_filters"], current=requested)
        if changed or account_changed:
            self.prepared.pop(tid, None)
            if last["session"]:
                cause = "The session account changed" if account_changed else "The task selection changed"
                message = (f"{cause}. Start a new session with the full task below. "
                           "Inspect the work already in the checkout and continue from it.\n\n" + message)
            if account_changed:
                task["fields"].pop("session", None)

        # A retry of the same request reuses the work the prepare step already did.
        chosen = self.prepared.get(tid)
        deps = [self.store.get(d) for d in task["deps"]]
        if chosen is None:
            code, out = self.step(task, "prepare", {"task": task, "deps": deps, "message": message,
                                                    "resume": going_on, "attempt": self.runs.count(tid, "ended") + 1})
            if code is None:
                return self.wait(tid, out) if out else False
            if code != 0:
                self.step_failed(task, "prepare", out)
                self.block(tid, f"prepare failed: {out[-500:]}")
                return True
            chosen = json.loads(out) if out else {}
        if chosen.get("wait"):
            return self.wait(tid, chosen["wait"])
        if chosen.get("block"):  # the step found the task cannot go on: the task's matter, not echo's failure
            self.block(tid, str(chosen["block"])[-500:])
            return True
        try:
            # Rebuilding an environment must not discard tags added on the first attempt.
            base = prior if retry else requested
            filters = prepared_filters(base, chosen, self.store.workflow.mechanical_tags.get(task["type"]))
            if chosen.get("mechanical") is True:
                going_on = False
            elif going_on and not same_filters(filters, prior):
                raise TaskError("prepare cannot change the session's tags on resume. Set new tags on the task")
        except TaskError as e:
            self.block(tid, f"invalid prepare selection: {e}")
            return True
        self.prepared.pop(tid, None)
        if account_changed and not chosen.get("cwd"):
            chosen["cwd"] = last["cwd"]
        if going_on and last["state"] != "no_candidate":
            self.check_ttl(task, chosen, last)
        if not self.start(task, filters, chosen, message, last if going_on else None):
            return False
        self.waiting.pop(tid, None)
        return True

    def check_ttl(self, task: dict, chosen: dict, last: dict) -> None:
        """A session resumed after its prompt cache expired pays its whole context again: a red flag."""
        if not last["model"]:
            return
        ttl = ttl_of(task, chosen, self.cfg)
        files = [Path(p) for p in (last["chat"], last["log"]) if p and Path(p).exists()]
        if not files:
            return
        gap = time.time() - max(p.stat().st_mtime for p in files)
        if gap > seconds(ttl):
            text = (f"task #{task['id']} ({task['type']}) resumed {gap / 60:.0f} min after its session went quiet, "
                    f"past its cache TTL {ttl}: the whole context is paid again")
            problems.add(self.api, text, source="runner", task=task["id"], echo=True, kind="ttl-missed")
            self.event("ttl-missed", task["id"], gap_min=round(gap / 60), ttl=ttl)

    def wait(self, tid: int, why: str, **details) -> bool:
        if self.waiting.get(tid, ("",))[0] != why:
            self.event("waiting", tid, why=why, **details)
        self.waiting[tid] = (why, time.time())
        return False

    def start(self, task: dict, filters: dict, chosen: dict, message: str, last: dict | None) -> bool:
        tid = task["id"]
        held = self.chain_hold(task)
        current = self.store.get(tid)
        if current["status"] != "work" or tid in self.store.suspended_tasks():
            return False  # moved or suspended during the check
        if held:
            return self.wait(tid, held)
        build = self.store.chain_build(tid)
        try:
            self.api.env(build)
        except self.api.EchoError as e:
            self.block(tid, f"the chain's set cannot run: {e}")
            return True
        cwd = chosen.get("cwd") or (last and last["cwd"]) or str(self.root)
        session = last["session"] if last else None
        request = {"task_filters": selection(task["fields"]), "filters": filters, "message": message}
        if last and self.runs.request(last).get("session_account_changed"):
            # Admission checks ownership again before exposing a native session to the CLI.
            # An account that returned while queued can still resume. Bound this to one retry.
            request["account_recheck"] = True
        if "env" not in chosen:
            # Environment values must be reconstructed by prepare after a restart.
            request["prepared"] = {k: v for k, v in chosen.items() if k != "input"}
        rid = self.runs.add_run(tid, cwd=cwd, session=session, request=json.dumps(request),
                                build=build or str(self.api.set.path),
                                backend=last["backend"] if last else None, model=last["model"] if last else None)
        self.store.mark_started(tid, rid)
        log = self.logs / f"{rid}.log"
        prompt_file = log.with_suffix(".prompt.md")
        output = log.with_suffix(".client.jsonl")
        if last:
            # Keep the original snapshot for consumers such as compress and keys.
            # Only the continuation message is sent to the resumed CLI.
            original = Path(last["log"]).with_suffix(".prompt.md") if last["log"] else None
            prompt = original.read_text(encoding="utf-8") if original and original.is_file() else ""
        else:
            prefix = (message + "\n\n---\n\n") if message else ""
            prompt = prefix + (chosen.get("input") or default_input(task))
        prompt_file.write_text(prompt, encoding="utf-8")
        job = {**filters, "task": tid, "prompt_file": str(prompt_file), "message": message if last else "",
               "cwd": cwd, "log": str(log), "session": session, "job": chosen.get("job") or "task",
               "tools": chosen.get("tools", True), "build": build, "ttl": ttl_of(task, chosen, self.cfg),
               "network_retries": self.cfg["network_retries"],
               "env": {**chosen.get("env", {}), SCOPE_ENV: str(tid), RUN_ENV: str(rid)}}
        self.runs.update_run(rid, log=str(log), chat=str(log))
        with output.open("w", encoding="utf-8") as out:
            try:
                proc = client.start(self.api, job, out)
            except (OSError, self.api.EchoError) as e:
                self.runs.end_run(rid, "failed", 1, str(e))
                self.block(tid, f"cannot start agent client: {e}")
                return True
        self.runs.update_run(rid, pid=proc.pid)
        self.active[rid] = Active(rid, tid, proc, job, output, chosen)
        self.event("started", tid, rid, **filters, session=session)
        return True

    def defer(self, tid: int, state: str, until: str | None, message: str, why: str | None = None) -> None:
        if until:
            self.deadlines[tid] = datetime.fromisoformat(until.replace("Z", "+00:00")).timestamp()
        else:
            self.deadlines[tid] = time.time() + self.cfg["wait_seconds"]
        timing = f"until {until}" if until else "(release time unknown)"
        text = f"{state}: {why} {timing}" if why else f"{state} {timing}"
        self.wait(tid, text, state=state, free_at=until, **({"reason": why} if why else {}))
        self.pending.append((tid, message))

    def resting(self, tid: int) -> bool:
        """The task's prepare asked to wait a moment ago: do not ask again yet."""
        if tid in self.deadlines:
            return time.time() < self.deadlines[tid]
        w = self.waiting.get(tid)
        return w is not None and time.time() - w[1] < self.cfg["wait_seconds"]

    def pending_now(self) -> list[tuple[int, str]]:
        """Sessions waiting to continue, but those of a suspended chain (they wait for the resume, not for the runner)
        and those waiting for an exclusion key held by a task the runner does not run (blocked, say)."""
        held, ex = self.store.suspended_tasks(), self.store.exclusion()
        return [p for p in self.pending if p[0] not in held and not ex.waits(p[0])]

    def excludes(self, ex, tid: int, skip: set) -> bool:
        """The task may not go now: another task or a chain holds one of its exclusion keys, or a waiting task
        ahead of it needs the key. Said once in the log per reason."""
        w = ex.waits(tid, skip)
        if w is None:
            self.excluded.pop(tid, None)
            return False
        if self.excluded.get(tid) != w["text"]:
            self.excluded[tid] = w["text"]
            self.event("excluded", tid, why=w["text"])
        return True

    def with_notes(self, tid: int, msg: str) -> str:
        """A queued message with the task's notes set since its last run started: the message was made before them
        (a sync's note to a task of its suspended chain, which waited in the queue for the resume)."""
        last = self.runs.last_run(tid)
        notes = new_notes(self.store, self.store.get(tid), last["started"] if last else None)
        return f"{msg}\n\nThe task has new notes:\n\n{notes}" if notes else msg

    def take(self) -> None:
        free = self.cfg["threads"] - len(self.active) - len(self.finishing)  # a `finish` runs tests: it takes a place
        if free <= 0:  # no place: keep the pending queue (first message per task), start nothing and read nothing else
            kept, seen = [], set()
            for tid, msg in self.pending:
                if tid not in seen:
                    seen.add(tid)
                    kept.append((tid, msg))
            self.pending = kept
            return
        running = self.busy_tasks()
        held = self.store.suspended_tasks()  # a suspended chain starts no task and no next step
        # Use the same snapshot when requeuing. A deadline may pass inside this loop.
        resting = {t for t in self.waiting if self.resting(t)}
        busy = running | held | resting
        ex = None  # read on the first task that needs exclusion, again after every start

        def exclusion():
            nonlocal ex
            if ex is None:
                ex = self.store.exclusion()
            return ex

        pending, self.pending = self.pending, []
        later, seen = [], set()
        for tid, msg in pending:
            if tid in seen:
                continue
            seen.add(tid)
            if free <= 0:
                self.pending.append((tid, msg))
                continue
            stopped = tid in held or tid in self.store.suspended_tasks()  # asked again: a suspend may have come meanwhile
            if self.store.get(tid)["status"] != "work":
                self.deadlines.pop(tid, None)
                self.prepared.pop(tid, None)
                self.waiting.pop(tid, None)
                continue
            if stopped or tid in resting or tid in running:
                later.append((tid, msg))
                continue
            if self.excludes(exclusion(), tid, busy):
                later.append((tid, msg))
                continue
            if self.launch(tid, self.with_notes(tid, msg), resume=True):
                busy.add(tid)
                free -= 1
                ex = self.store.exclusion()
            else:
                later.append((tid, msg))
        self.pending += later
        for t in self.store.find(statuses=["repeat"]):
            if free <= 0:
                return
            if t["id"] in busy or t["id"] in self.store.suspended_tasks() or self.excludes(exclusion(), t["id"], busy):
                continue
            last = self.runs.last_run(t["id"])
            notes = new_notes(self.store, t, last["started"] if last else None)
            move(self.store, t["id"], "work", "runner: repeat")
            if self.launch(t["id"], MESSAGES["repeat"].format(notes=notes or "(see the task)"), resume=True):
                busy.add(t["id"])
                free -= 1
                ex = self.store.exclusion()
            else:
                self.store.move_from(t["id"], "work", "repeat", "runner: waiting")
        ready = self.store.find(statuses=[POOL], ready=True)
        skip = busy | {t["id"] for t in ready if any(d in running for d in t["deps"])}  # cannot go: come before nobody
        while free > 0 and ready:
            t = pick_ready(ready, self.rng)
            ready.remove(t)
            if t["id"] in held:
                continue
            if any(d in running for d in t["deps"]):
                continue  # a dependency moved itself to done, but its session or `finish` has not ended yet
            if t["id"] not in busy and self.excludes(exclusion(), t["id"], skip):
                continue
            if t["id"] not in busy and self.store.claim(t["id"]):
                if t["id"] in self.store.suspended_tasks():  # suspended between the list and the claim: give it back
                    move(self.store, t["id"], POOL, "runner: chain suspended")
                    continue
                if t["id"] not in self.waiting:
                    self.event("took", t["id"], title=t["title"])
                if self.launch(t["id"]):
                    free -= 1
                    ex = self.store.exclusion()
                else:
                    self.store.move_from(t["id"], "work", POOL, "runner: waiting")

    # --- watching ---

    def client_columns(self, tid: int, result: dict) -> dict:
        cols = {}
        if result.get("instance"):
            sid = result.get("session")
            cols.update(backend=result["instance"], model=result["model"], session=sid)
            # Keep the run's stream and prompt discoverable until the final record.
            if "outcome" in result:
                cols["log"] = result["log"]
            if sid and self.store.get(tid)["fields"].get("session") != sid:
                self.store.field(tid, "session", sid)
        if result.get("spend") is not None:
            cols["spend"] = json.dumps(result["spend"])
        return cols

    def stuck(self, a: Active) -> Stuck | None:
        run = self.runs.run(a.rid)
        started = run["started"]
        transcript, since_cmd = client.activity(self.api, a.task, run["session"])
        if transcript and transcript != run["chat"]:
            self.runs.update_run(a.rid, chat=transcript)
        chat = Path(transcript or a.job["log"])
        calls = pending_calls(Path(transcript) if transcript else None)
        fallback = since_cmd if since_cmd and not before(since_cmd, started) else None
        if calls is None:  # no native transcript: the adapter's timestamp is all there is
            calls, since = [], fallback
        else:
            calls = [call for call in calls if not before(call.timestamp, started)]
            timed = [call for call in calls if call.timestamp and not call.background]
            since = min((call.timestamp for call in timed), default=None)
            if calls and not since:
                since = fallback
        if since:
            minutes = ago(since) / 60
            hours = minutes / 60
            if hours <= self.cfg["command_hours"]:
                return None
            timed = [call for call in calls if call.timestamp and not call.background]
            oldest = min(timed, key=lambda call: call.timestamp) if timed else None
            exceeded = oldest.command if oldest else None
            last = next((call.command for call in reversed(calls) if call.command), None)
            if not exceeded:
                exceeded, last = last, None
            elif last == exceeded:
                last = None
            return Stuck(f"one command has run for {hours:.1f} h", minutes, exceeded, last)
        activity = min([ago(run["started"])] + [time.time() - p.stat().st_mtime
                                                 for p in {chat, Path(a.job["log"])} if p.exists()])
        minutes = activity / 60
        if minutes <= self.cfg["stuck_minutes"]:
            return None
        last = next((call.command for call in reversed(calls) if call.command), None)
        return Stuck(f"no activity for {minutes:.0f} min", minutes, last)

    def watch(self) -> None:
        for rid, a in list(self.active.items()):
            try:
                stat = a.output.stat()
                stamp = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                stamp = None
            if stamp is None or stamp != a.row_file:
                row = read_client(a.output)
                a.row_file, a.row = stamp, row
            else:
                row = a.row or {}
            if row.get("instance") and "outcome" not in row and row != a.announced:
                a.job["log"] = row["log"]
                self.runs.update_run(a.rid, **self.client_columns(a.task, row))
                a.announced = row
            code = a.proc.poll()
            if code is not None:
                self.finished(a, code)
                continue
            if self.store.status_of(a.task) == "dropped":
                self.stop(a, "cancelled", "the task was dropped")
                continue
            if self.handed(a):
                if time.time() - a.handed >= self.cfg["handin_seconds"]:  # its work is over: the finish goes on
                    client.cancel(a.proc)
                    self.finished(a, a.proc.returncode)
                continue
            now = time.time()
            if now < a.stuck_at:
                continue
            a.stuck_at = now + max(0.25, self.cfg["poll_seconds"])
            stuck = self.stuck(a)
            if stuck:
                why = stuck.why
                if not self.stop(a, "stuck", why):
                    continue
                if self.runs.recent(a.task, 2) == ["stuck", "stuck"]:
                    self.block(a.task, f"the agent got stuck twice ({why})")
                else:
                    message = stuck_message(stuck)
                    run = self.runs.run(a.rid)
                    request = self.runs.request(run)
                    request["stuck_message"] = message
                    self.runs.update_run(a.rid, request=json.dumps(request, ensure_ascii=False))
                    self.pending.append((a.task, message))

    def handed(self, a: Active) -> bool:
        """Whether the agent handed its task in during this run; logged once, when first seen."""
        h = self.store.handed_in(a.task)
        if not h or h["run"] != a.rid:
            return False
        if a.handed is None:
            a.handed = time.time()
            self.event("handed-in", a.task, a.rid)
        return True

    def stop(self, a: Active, state: str, note: str) -> bool:
        """A completed response takes precedence over an interruption."""
        client.cancel(a.proc)
        del self.active[a.rid]
        result = read_client(a.output)
        if "outcome" in result:
            self.complete(self.runs.run(a.rid), result, a.prepared)
            return False
        self.runs.end_run(a.rid, state, a.proc.returncode, note, **self.client_columns(a.task, result))
        self.event(state, a.task, a.rid, note=note)
        return True

    def finished(self, a: Active, code: int) -> None:
        del self.active[a.rid]
        self.handed(a)  # log a hand-in even when the agent ended before a poll saw it
        result = read_client(a.output)
        result.setdefault("code", code)
        self.complete(self.runs.run(a.rid), result, a.prepared)

    def complete(self, run: dict, result: dict, prepared: dict | None = None) -> None:
        """Consume the final client record on normal exit, stop or crash recovery."""
        tid, rid = run["task"], run["id"]
        task = self.store.get(tid)
        code, outcome = result["code"], result.get("outcome", "failed")
        if task["status"] == "dropped":
            self.runs.end_run(rid, "cancelled", code)
            return
        cols = self.client_columns(tid, result)
        for retry in range(result.get("network_retries", 0)):
            self.event("retry", tid, rid, attempt=retry + 1)
        log = cols.get("log") or run["log"]
        if run["log"] and log != run["log"]:
            # The final hop owns a different log. Consumers and future resumes
            # find the original input next to the log recorded for the run.
            prompt = Path(run["log"]).with_suffix(".prompt.md")
            if prompt.is_file():
                Path(log).with_suffix(".prompt.md").write_bytes(prompt.read_bytes())
        if task["status"] == "work" and not task["handed_in"] and outcome != "done":
            # A network-only failure across every eligible route has already
            # used the runner's finite retry budget inside the client.
            exhausted = (result.get("reason") == "network" and
                         result.get("network_retries", 0) >= self.cfg["network_retries"])
            if outcome in CLIENT_WAITS and not exhausted:
                request = self.runs.request(run)
                message = MESSAGES["limited"] if outcome == "limited_wait" else request.get("message", "")
                until = result.get("free_at")
                if outcome == "no_candidate" and run["session"] and result.get("reason") == "session_account_changed":
                    # Save the restart decision atomically with the pending message, even across runner restarts.
                    cols["request"] = json.dumps(dict(request, session_account_changed=True))
                    until = None
                why = result.get("why")
                why = why.strip() if isinstance(why, str) and why.strip() else None
                self.runs.end_wait(rid, outcome, code, until, message, **cols)
                self.event(outcome, tid, rid, free_at=until, **({"why": why} if why else {}))
                self.restore_wait(self.runs.run(rid), prepared, why)
                return
            reason = result.get("reason") or result.get("error")
            if reason == "network" and not exhausted and self.retries.get(tid, 0) < self.cfg["network_retries"]:
                self.retries[tid] = self.retries.get(tid, 0) + 1
                self.runs.end_run(rid, "interrupted", code, reason, **cols)
                self.event("retry", tid, rid, attempt=self.retries[tid])
                self.pending.append((tid, MESSAGES["network"]))
                return
            output = self.logs / f"{rid}.client.jsonl"
            reason = reason or f"agent client failed (see {output})"
            self.runs.end_run(rid, "failed", code, reason, **cols)
            self.event("agent-failed", tid, rid, code=code, reason=reason)
            self.block(tid, reason)
            return
        if "reply" in result:
            Path(log).with_suffix(".reply").write_text(result["reply"], encoding="utf-8")
        self.retries.pop(tid, None)
        # Keep exclusion keys held from the session through the finish; it starts pending and becomes running only
        # when a place and its chain's set allow.
        if self.step_of(task):
            self.runs.end_run(rid, "ended", code, finish="pending", finish_started=now(), **cols)
            self.mark_pending(rid, tid, code)
        else:
            self.runs.end_run(rid, "ended", code, **cols)
            self.start_finish(task, rid, code)

    def restore_wait(self, run: dict, prepared: dict | None = None, why: str | None = None,
                     recovering: bool = False) -> None:
        tid = run["task"]
        wait = self.runs.wait_info(run)
        request = self.runs.request(run)
        if request.get("session_account_changed"):
            event = "session-account-changed" if request.get("account_recheck") else "session-account-recheck"
            self.event(event, tid, run["id"])
            self.pending.append((tid, wait.message))
            return
        if prepared is None and "prepared" in request and run["log"]:
            prompt = Path(run["log"]).with_suffix(".prompt.md")
            if prompt.is_file():
                text = prompt.read_text(encoding="utf-8")
                if request.get("message") and not run["session"]:
                    text = text.removeprefix(request["message"] + "\n\n---\n\n")
                prepared = dict(request["prepared"], input=text)
        if prepared is not None:
            self.prepared[tid] = prepared
        if why is None and run["state"] in CLIENT_WAITS:
            saved = read_client(self.logs / f"{run['id']}.client.jsonl")
            if not saved and run["log"]:
                saved = read_client(Path(run["log"]).with_suffix(".client.jsonl"))
            why = saved.get("why")
            why = why.strip() if isinstance(why, str) and why.strip() else None
        until = wait.free_at
        if recovering and why and "busy: " in why:
            until = None  # the busy agent may be free by now; older versions stored another agent's quota date here
        self.defer(tid, run["state"], until, wait.message, why)

    # --- finish: in the background, the loop goes on ---

    def mark_pending(self, rid: int, tid: int, code: int | None) -> None:
        """Persist a finish that waits to start: not a process, but its task's finish is not concluded."""
        self.pending_finishes[rid] = (tid, code)
        run = self.runs.run(rid)
        if run["finish"] != "pending":
            self.runs.update_run(rid, finish="pending", finish_started=run["finish_started"] or now())

    def cancel_pending_finish(self, rid: int, tid: int) -> None:
        """Close a finish whose task was dropped: no process starts, and its keys are released."""
        self.runs.update_run(rid, finish="cancelled")
        self.pending_finishes.pop(rid, None)
        self.waiting.pop(tid, None)
        self.deadlines.pop(tid, None)

    def has_pending_finish(self, tid: int) -> bool:
        return any(t == tid for t, _ in self.pending_finishes.values())

    def start_finish(self, task: dict, rid: int, code: int | None) -> None:
        tid = task["id"]
        self.pending_finishes.pop(rid, None)
        ref = self.step_of(task)
        if not ref:
            self.waiting.pop(tid, None)
            self.after_finish(tid, rid, code, 0, "")
            return
        if task["status"] == "dropped":
            self.cancel_pending_finish(rid, tid)
            return
        if tid in self.store.suspended_tasks():
            self.mark_pending(rid, tid, code)
            return
        held = self.chain_hold(task)
        current = self.store.get(tid)
        if current["status"] == "dropped":
            self.cancel_pending_finish(rid, tid)
            return
        if tid in self.store.suspended_tasks():
            self.mark_pending(rid, tid, code)
            return
        if held:
            self.mark_pending(rid, tid, code)
            self.wait(tid, held)
            return
        self.waiting.pop(tid, None)
        build = self.store.chain_build(tid)
        try:
            argv, env = self.api.command(*ref, ["finish"], build), self.api.env(build)
        except self.api.EchoError as e:
            self.after_finish(tid, rid, code, 1, f"the chain's set cannot run: {e}")
            return
        payload = self.logs / f"{rid}.finish.json"
        payload.write_text(json.dumps({"task": task, "run": self.runs.run(rid)}, ensure_ascii=False), encoding="utf-8")
        log = self.logs / f"{rid}.finish.log"
        out = open(log, "w", encoding="utf-8", errors="replace")
        self.runs.update_run(rid, finish="running", finish_started=now())  # before it starts: its keys stay held
        with open(payload, encoding="utf-8") as stdin:
            proc = subprocess.Popen(argv, stdin=stdin, stdout=out, stderr=subprocess.STDOUT, cwd=self.root, env=env,
                                    start_new_session=os.name != "nt")
        self.finishing[rid] = Finishing(rid, tid, code, proc, out, log)
        self.event("finishing", tid, rid)

    def admit_finishes(self) -> None:
        """Start the pending finishes that may go now, each taking a place of its own. A dropped task closes its
        pending finish, a suspended chain and a full runner keep waiting, and a chain behind its branch waits with
        its reason."""
        for rid, (tid, code) in list(self.pending_finishes.items()):
            task = self.store.get(tid)
            if task["status"] == "dropped":
                self.cancel_pending_finish(rid, tid)
                continue
            if self.resting(tid) or tid in self.store.suspended_tasks():
                continue
            if self.cfg["threads"] - len(self.active) - len(self.finishing) <= 0:
                continue
            self.start_finish(task, rid, code)

    def watch_finishes(self) -> None:
        for f in list(self.finishing.values()):
            rc, why = f.proc.poll(), ""
            if rc is None:
                if time.time() - f.began < self.cfg["finish_minutes"] * 60:
                    continue
                client.stop(f.proc)
                rc, why = f.proc.returncode or 1, f"the finish ran over {self.cfg['finish_minutes']} min and was stopped"
            self.end_finish(f, rc, why)
        self.admit_finishes()

    def end_finish(self, f: Finishing, rc: int, why: str = "") -> None:
        f.out.close()
        del self.finishing[f.rid]
        try:
            (self.logs / f"{f.rid}.finish.json").unlink(missing_ok=True)
        except OSError:  # Windows: a process the finish started still holds it (its stdin); a leftover, never a crash
            pass
        out = f.log.read_text(encoding="utf-8", errors="replace").strip()
        self.after_finish(f.task, f.rid, f.code, rc, why or out)

    def after_finish(self, tid: int, rid: int, code: int | None, rc: int, out: str) -> None:
        if self.runs.run(rid)["finish"]:
            self.runs.update_run(rid, finish="ok" if rc == 0 else "failed")
        echoed = False
        if rc != 0:
            echoed = self.step_failed(self.store.get(tid), "finish", out)
            self.event("finish-failed", tid, rid, error=out[-500:])
        if self.store.get(tid)["status"] == "work" and self.store.handed_in(tid):
            self.settle(tid, rid, rc, out, echoed)  # a finish that moved the task itself has decided already
        status = self.store.get(tid)["status"]
        self.event("ended", tid, rid, status=status)
        if status == "work":
            self.runs.end_run(rid, "unfinished", code)
            n = self.cfg["unfinished_limit"]
            if self.runs.recent(tid, n) == ["unfinished"] * n:
                self.block(tid, f"the session ended {n} times in a row with the task still in work")
            else:
                self.pending.append((tid, MESSAGES["unfinished"]))

    def settle(self, tid: int, rid: int, rc: int, out: str, echoed: bool = False) -> None:
        """The finish of a handed-in task ended and left it in work: passed, the task is done; failed, it is blocked
        (never done on a finish that did not pass) and a problem says so (echo's, when its type is an echo unit's)."""
        if rc != 0:
            self.block(tid, f"handed in, but its finish failed: {out[-500:]}")
            if not echoed:
                problems.add(self.api, f"task #{tid} was handed in, but its finish failed; it is blocked: {out[-500:]}",
                             source="runner", task=tid)
            return
        try:
            move(self.store, tid, "done", "runner: handed in, its finish passed", judged=True)
        except TaskError as e:
            self.block(tid, f"handed in and its finish passed, but the move to done was refused: {e}")
            return
        self.event("done", tid, rid)

    def drain(self) -> None:
        """Waits for the running `finish` steps: one stopped halfway through a PR is worse than a late stop."""
        for f in list(self.finishing.values()):
            self.say(f"waiting for the finish of #{f.task}")
            f.proc.wait()
            self.end_finish(f, f.proc.returncode)

    # --- the loop ---

    def recover(self) -> None:
        """The client supervisor stops with its parent. Recover recorded sessions and unfinished steps: a finish
        that was running with the old runner or waiting in the table comes back pending for admission."""
        finishing = self.runs.finishing()
        pending = self.runs.pending_finishes()
        replayed = set()
        for r in self.runs.open_runs():
            result = read_client(Path(r["log"]).with_suffix(".client.jsonl")) if r["log"] else {}
            if "outcome" in result:
                self.complete(r, result)
                replayed.add(r["task"])
            else:
                self.runs.end_run(r["id"], "interrupted", None, "the runner stopped",
                                  **self.client_columns(r["task"], result))
        for r in [*finishing, *pending]:
            rid, tid = r["id"], r["task"]
            if rid in self.pending_finishes:
                continue  # complete just queued it
            task = self.store.get(tid)
            if task["status"] == "dropped":
                self.cancel_pending_finish(rid, tid)
                continue
            if self.runs.run(rid)["finish"] == "running":
                self.runs.update_run(rid, finish="pending")
            self.mark_pending(rid, tid, r["code"])
            self.event("recover-finish", tid, rid)
        for t in self.store.find(statuses=["work"]):
            if t["id"] in replayed:
                continue
            if t["handed_in"]:
                if not self.has_pending_finish(t["id"]):
                    run = self.runs.last_run(t["id"])
                    if self.runs.has_run(t["handed_in"]["run"]):
                        run = self.runs.run(t["handed_in"]["run"])
                    if run is None:  # its runs pruned (log_days): no finish runs without one, nor is it done
                        self.block(t["id"], f"handed in, but its run {t['handed_in']['run']} is gone (older than "
                                            f"log_days): its finish cannot run; look at it and move it by hand")
                        continue
                    self.event("recover-handin", t["id"], run["id"])
                    self.mark_pending(run["id"], t["id"], run["code"])
                continue
            last = self.runs.last_run(t["id"])
            if last and last["state"] in CLIENT_WAITS:
                self.restore_wait(last, recovering=True)
            elif last and last["state"] in ("interrupted", "unfinished", "stuck"):
                saved = self.runs.request(last).get("stuck_message") if last["state"] == "stuck" else None
                key = "unfinished" if last["state"] == "unfinished" else "restarted"
                self.pending.append((t["id"], saved or MESSAGES[key]))
                self.event("recover", t["id"], last["id"])

    def prune(self) -> None:
        if time.time() - self.last_prune < 3600:
            return
        self.last_prune = time.time()
        for log in self.runs.prune(self.cfg["log_days"]):
            for p in (Path(log).with_suffix(ext) for ext in (".log", ".prompt.md", ".client.jsonl", ".reply")):
                p.unlink(missing_ok=True)

    def studio_info(self) -> dict:
        """What Studio shows about this runner; sent with every beat."""
        return {"root": str(self.root), "name": self.root.name, "started": self.started, "threads": self.cfg["threads"],
                "busy": len(self.active) + len(self.finishing), "version": self.api.set.hash[:12]}

    def run(self, once: bool = False) -> int:
        why = self.runs.acquire(self.cfg["threads"])
        if why:
            print(why, file=sys.stderr)
            return 1
        self.started = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.event("runner-started", threads=self.cfg["threads"])
        pulse = self.runs.pulse().start()
        beacon = Beacon(self.api, self.studio_info, self.say).start()
        try:
            self.recover()
            while not self.runs.stop_asked():
                self.services.check()
                self.prune()
                self.watch()
                self.watch_finishes()
                self.take()
                if once and not self.active and not self.finishing and not self.pending_now():
                    break
                time.sleep(self.cfg["poll_seconds"])
        except KeyboardInterrupt:
            pass
        finally:
            for a in list(self.active.values()):
                self.stop(a, "interrupted", "the runner stopped")
            try:
                self.drain()
            except KeyboardInterrupt:
                pass  # left running: the next start runs them again
            self.services.stop()
            self.runs.release()
            pulse.stop()
            beacon.stop()
            self.event("runner-stopped")
        return 0


def waiting_reasons(runs: Runs, r, limits: dict[str, str]) -> dict[str, str]:
    """Short why of each current client wait, from this runner's own waiting events. Only tasks still in
    work whose latest run is a client wait count, as for dated waits in Runs.waits."""
    if not r or r["pid"] is None or not runs.alive():
        return {}
    waiting = {str(row[0]) for row in runs.db.execute(
        "SELECT r.task FROM runs r JOIN tasks t ON t.id=r.task WHERE t.status='work' "
        f"AND r.state IN ({','.join('?' * len(CLIENT_WAITS))}) "
        "AND r.id=(SELECT MAX(id) FROM runs WHERE task=r.task)", CLIENT_WAITS)}
    if not waiting:
        return {}
    out = {}
    for tid, (event, data) in runs.latest_events(None, r["events"]).items():
        if event != "waiting" or str(tid) not in waiting:
            continue
        try:
            details = json.loads(data)
        except (TypeError, ValueError, AttributeError):
            continue
        why = details.get("reason")
        if not isinstance(why, str) or not why.strip():
            continue
        if details.get("free_at") and str(tid) not in limits:
            continue
        out[str(tid)] = why.strip().splitlines()[0]
    return out


def status(store: Store) -> dict:
    """The runner as `status --json` gives it (Studio reads it)."""
    runs = Runs(store)
    r = runs.row()
    limits = runs.waits()
    out = []
    for run in runs.open_runs():
        t = store.get(run["task"])
        chat = Path(run["chat"]) if run["chat"] else None
        last = datetime.fromtimestamp(chat.stat().st_mtime, timezone.utc).isoformat(timespec="seconds") \
            if chat and chat.exists() else None
        out.append({"run": run["id"], "task": t["id"], "title": t["title"], "status": t["status"],
                    "backend": run["backend"], "model": run["model"], "session": run["session"], "chat": run["chat"],
                    "log": run["log"], "cwd": run["cwd"], "build": run["build"], "started": run["started"],
                    "seconds": round(ago(run["started"])), "last_activity": last})
    finishing = []
    for run in runs.finishing():
        t = store.get(run["task"])
        finishing.append({"run": run["id"], "task": t["id"], "title": t["title"], "status": t["status"],
                          "started": run["finish_started"], "seconds": round(ago(run["finish_started"])),
                          "log": str(Path(run["log"]).with_suffix(".finish.log")) if run["log"] else None})
    return {"alive": runs.alive(), "pid": r["pid"] if r else None, "host": r["host"] if r else None,
            "started": r["started"] if r else None, "heartbeat": r["heartbeat"] if r else None,
            "threads": r["threads"] if r else None, "runs": out, "finishing": finishing,
            "limits": limits, "waiting": waiting_reasons(runs, r, limits),
            "suspended": {str(root): sorted(held) for root, held in store.suspended().items()},
            "exclusive": store.exclusion().table(),
            "syncs": {str(root): task for root, task in store.syncs().items()}}
