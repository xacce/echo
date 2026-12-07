"""Run coding agents (claude, codex, opencode) non-interactively: one call, or a parallel batch.

    python _echo/echo.py run agents call --backend B --model M [--effort E] --prompt-file P [--message TEXT]
                                         [--cwd DIR] [--timeout SEC] [--log FILE]
    python _echo/echo.py run agents batch JOBS.json [--parallel N] [--check-clean DIR]

A job is a dict with the call's fields: backend, model, effort, prompt_file, message, cwd, timeout, log.
`batch` prints a JSON list of {"id", "code", "seconds", "log"}; code 124 = timeout, 127 = CLI not found.
Timeout: at most MAX_TIMEOUT (600 s), which is also the default; a bigger one is an error, nothing runs.
With --check-clean DIR it fails (exit 1) when the agents changed the git working tree of DIR.
The agent's own output files are the caller's business; this script only runs the CLI and keeps its log.

Backends:
- claude: `claude -p --model M [--effort E]`, permissions bypassed, prompt + message on stdin.
- codex: `codex exec -m M [-c model_reasoning_effort=E]`, sandbox and approvals bypassed, prompt + message on stdin.
- opencode: `opencode run --standalone -m M[#E] --auto -f TASK`, TASK = prompt + message in one file (next to the
  log): on Windows opencode is a .cmd shim that cuts a multi-line argument. `--standalone` is required: without it
  the session keeps running in the background service after the client is killed.
"""
import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BACKENDS = ("claude", "codex", "opencode")
TIMEOUT_CODE, MISSING_CODE = 124, 127
MAX_TIMEOUT = 600
IGNORED_CHANGES = ("_echo/hits.jsonl",)  # echo's own usage stats, written by any agent that loads knowledge


def command(job: dict) -> tuple[list[str], str | None]:
    """The CLI argv and its stdin text for a job."""
    backend, model, effort = job["backend"], job["model"], job.get("effort")
    prompt = Path(job["prompt_file"]).read_text(encoding="utf-8")
    message = job.get("message") or ""
    stdin = prompt + ("\n\n---\n\n" + message if message else "") + "\n"
    if backend == "claude":
        argv = ["claude", "-p", "--model", model, "--dangerously-skip-permissions"]
        return argv + (["--effort", effort] if effort else []), stdin
    if backend == "codex":
        argv = ["codex", "exec", "-m", model, "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check"]
        return argv + (["-c", f"model_reasoning_effort={effort}"] if effort else []) + ["-"], stdin
    if backend == "opencode":
        # The message goes into the attached file, not argv: on Windows opencode is a .cmd shim and cmd.exe
        # cuts a multi-line argument at its first line break.
        task = Path(job["prompt_file"])
        if message:
            task = Path(job["log"]).with_suffix(".task.md") if job.get("log") else \
                Path(tempfile.mkstemp(suffix=".md", prefix="agents-task-")[1])
            task.parent.mkdir(parents=True, exist_ok=True)
            task.write_text(stdin, encoding="utf-8")
        m = f"{model}#{effort}" if effort else model
        argv = ["opencode", "run", "--standalone", "-m", m, "--auto", "-f", str(task)]
        return argv + ["Execute the task in the attached file."], None
    raise ValueError(f"unknown backend {backend!r}, expected one of {', '.join(BACKENDS)}")


def timeout_of(job: dict) -> float:
    """The job's timeout in seconds: MAX_TIMEOUT when unset, ValueError when above it."""
    t = job.get("timeout") or MAX_TIMEOUT
    if t > MAX_TIMEOUT:
        raise ValueError(f"timeout {t}s of job {job.get('id', '')!r} is above the limit of {MAX_TIMEOUT}s")
    return t


def _kill_tree(p: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
    else:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def call(job: dict) -> dict:
    """Run one job to the end or its timeout. Returns {"id", "code", "seconds", "log"}."""
    timeout = timeout_of(job)
    argv, stdin = command(job)
    exe = shutil.which(argv[0])
    log = Path(job["log"]) if job.get("log") else Path(os.devnull)
    if job.get("log"):
        log.parent.mkdir(parents=True, exist_ok=True)
    res = {"id": job.get("id", ""), "log": str(log), "seconds": 0.0}
    if exe is None:
        with open(log, "w", encoding="utf-8") as out:
            out.write(f"{argv[0]}: command not found\n")
        return {**res, "code": MISSING_CODE}
    start = time.monotonic()
    with open(log, "w", encoding="utf-8", errors="replace") as out:
        p = subprocess.Popen([exe, *argv[1:]], cwd=job.get("cwd") or None, stdout=out, stderr=subprocess.STDOUT,
                             stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                             text=True, encoding="utf-8", errors="replace", start_new_session=os.name != "nt")
        try:
            p.communicate(stdin, timeout=timeout)
            code = p.returncode
        except subprocess.TimeoutExpired:
            _kill_tree(p)
            p.wait()
            out.write(f"\n[agents] killed after {timeout}s\n")
            code = TIMEOUT_CODE
    return {**res, "code": code, "seconds": round(time.monotonic() - start, 1)}


def worktree_changes(repo: str) -> set[str]:
    r = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=repo, capture_output=True,
                       text=True, encoding="utf-8")
    lines = {l for l in r.stdout.splitlines() if l.strip()}
    return {l for l in lines if l[3:].strip('"') not in IGNORED_CHANGES}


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
