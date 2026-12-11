"""Knowledge guard: an agent commit (a task session, a slot, any Claude/Codex/opencode session) may not change the
project's knowledge, areas or tags: what changes knowledge is the owner, who accepts it in the base branch. A rule for
the next agent goes in as `hint add` (its own file in _echo/hints, merges cleanly). Free: a bundle's installed copy of its
own knowledge, what a merge brings unchanged, a file put back as the base branch has it. Never writes."""
import os
import subprocess
import sys

AGENT_ENV = ("ECHO_TASK_SCOPE", "CLAUDECODE", "AI_AGENT", "CODEX_SANDBOX", "OPENCODE")
GUARDED = ("_echo/knowledge/", "_echo/areas/", "_echo/tags/")


def git(*args: str) -> str:
    r = subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8")
    return r.stdout.strip() if r.returncode == 0 else ""


def is_agent() -> bool:
    top = git("rev-parse", "--show-toplevel").replace("\\", "/")
    return ".slots/" in top or any(os.environ.get(k) for k in AGENT_ENV)


def base() -> str:
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    names = [git("config", f"branch.{branch}.echo-base"), "dev",
             git("symbolic-ref", "--short", "refs/remotes/origin/HEAD").removeprefix("origin/")]
    for name in filter(None, names):
        for ref in (f"origin/{name}", name):
            mb = git("merge-base", "HEAD", ref)
            if mb:
                return mb
    return ""


def blob(spec: str) -> str:
    return git("rev-parse", "-q", "--verify", spec)


def main() -> int:
    if not is_agent():
        return 0
    changed = git("diff", "--cached", "--name-only", "--diff-filter=ACMRD", "HEAD", "--", *GUARDED).splitlines()
    if not changed:
        return 0
    merge = "MERGE_HEAD" if blob("MERGE_HEAD") else ""
    b = base()
    bad = []
    for f in changed:
        if f.startswith("_echo/knowledge/"):
            rel = f[len("_echo/knowledge/"):]
            if git("ls-files", "--cached", "--", f"bundles/*/files/knowledge/{rel}", f"_echo/bundles/*/files/knowledge/{rel}"):
                continue
        staged = blob(f":{f}")
        if merge and staged == blob(f"{merge}:{f}"):
            continue
        if b and staged == blob(f"{b}:{f}"):
            continue
        bad.append(f)
    if not bad:
        return 0
    print("agents do not change the project's knowledge, areas or tags; propose the rule: "
          "`python _echo/echo.py hint add [--area A] [--tag T] \"text\"` (the owner accepts it in the base branch); "
          "put back: " + "; ".join(f"git restore --staged --worktree --source={b or 'HEAD'} -- {f}" for f in bad))
    return 1


sys.exit(main())
