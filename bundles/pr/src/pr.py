"""Branches and pull requests.

  start TASK [--branch B] [--base BASE]   a branch for the task (pr:start's provider, e.g. slots, reserves a slot
                                          instead): B (default task/TASK) from the dev branch (or BASE); a B that
                                          exists on origin is continued. BASE is remembered as the branch's PR base.
  open --title T [--body B] [--draft] [--base BASE]
                                          on a task branch: pr:before checks, push, the PR (gh) into BASE (default:
                                          the base given to `start`, else the dev branch) with the PR mark, pr:after;
                                          on an open PR only push
  verify NUMBER                           the PR was opened by `open` (its mark matches its branch)

Branches are pushed only by `open` (it sets ECHO_PR_PUSH=1); the guard on core:git-pre-push refuses other pushes
of branches but main, dev and staging; tags and deletions pass."""
import argparse
import json
import re
import subprocess

from . import branches, gh

PUSH_ENV = "ECHO_PR_PUSH"
MARK_RE = re.compile(r"<!-- echo-pr: branch=(\S+) -->")
TASK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
BASE_KEY = "branch.{}.echo-base"


def mark(branch: str) -> str:
    return f"<!-- echo-pr: branch={branch} -->"


def remembered_base(api, branch: str) -> str:
    """The PR base `start` remembered for the branch, or ""."""
    return api.git("config", BASE_KEY.format(branch), check=False)


def start(api, task: str, branch: str | None, base: str | None) -> None:
    provider = api.point("pr:start").provider()
    if provider is not None:
        provider({"task": task, "branch": branch, "base": base})
        return
    if not TASK_RE.match(task):
        raise api.EchoError(f"bad task name {task!r}: letters, digits, . _ - /")
    branch = branch or f"task/{task}"
    if api.git("status", "--porcelain", "--untracked-files=no"):
        raise api.EchoError("uncommitted changes: commit or stash them first")
    origin = branches.has_origin(api)
    b = (branches.fetch(api, base, "base") if origin else base) if base else branches.base(api)
    if origin and api.git("ls-remote", "--heads", "origin", branch, check=False):
        api.git("fetch", "-q", "origin", branch)
        api.git("switch", "-q", "-C", branch, f"origin/{branch}")
        print(f"branch {branch} continued from origin/{branch}")
    else:
        api.git("switch", "-q", "-c", branch, b)
        print(f"branch {branch} from {b}")
    if base:
        api.git("config", BASE_KEY.format(branch), base)


def open_pr(api, title: str, body: str, draft: bool, into: str | None) -> None:
    branch, dev = api.git("branch", "--show-current"), branches.role(api, "dev")
    if not branch or branch in {dev, branches.main(api)}:
        raise api.EchoError(f"not on a task branch (on {branch or 'a detached HEAD'}): `pr start <task>` first")
    if api.git("status", "--porcelain", "--untracked-files=no"):
        raise api.EchoError("uncommitted changes: commit them first")
    into = into or remembered_base(api, branch) or dev
    if into == dev:
        b = branches.base(api)
    elif branches.has_origin(api):
        b = branches.fetch(api, into, "base")
    else:
        b = into
    if api.git("rev-list", "--count", f"{b}..HEAD") == "0":
        raise api.EchoError(f"no commits on {branch} since {b}")
    gh_env = gh.env(api)
    payload = {"branch": branch, "base": b}
    try:
        api.point("pr:before").veto(payload)
    except api.Refused as e:
        raise api.EchoError("PR not opened. Do what the checks say, then run `pr open` again:\n\n"
                            + "\n\n".join(f"{cid}: {reason}" for cid, reason in e.reasons))
    push = subprocess.run(["git", "push", "-q", "-u", "origin", branch], cwd=api.project.root, capture_output=True,
                          text=True, encoding="utf-8", env={**gh_env, PUSH_ENV: "1"})
    if push.returncode != 0:
        raise api.EchoError(f"push failed: {(push.stderr or push.stdout).strip()}")
    view = gh.run(api, "pr", "view", branch, "--json", "url,state", env_=gh_env)
    if view.returncode != 0 and "no pull requests found" not in (view.stderr + view.stdout).lower():
        raise api.EchoError(f"pushed, but gh cannot read the PR of {branch}: {(view.stderr or view.stdout).strip()}")
    if view.returncode == 0 and json.loads(view.stdout).get("state") == "OPEN":
        print(f"pushed to the open PR {json.loads(view.stdout)['url']}")
        return
    body = f"{body.rstrip()}\n\n{mark(branch)}".lstrip()
    r = gh.run(api, "pr", "create", "--base", into, "--head", branch, "--title", title, "--body", body,
               *(["--draft"] if draft else []), env_=gh_env)
    if r.returncode != 0:
        raise api.EchoError(f"PR not created: {(r.stderr or r.stdout).strip()}")
    url = r.stdout.strip()
    print(url)
    api.point("pr:after").call({**payload, "url": url})


def verify(api, number: str) -> None:
    r = gh.run(api, "pr", "view", number, "--json", "body,headRefName")
    if r.returncode != 0:
        raise api.EchoError(f"cannot read PR {number}: {(r.stderr or r.stdout).strip()}")
    info = json.loads(r.stdout)
    m = MARK_RE.search(info.get("body") or "")
    if not m:
        raise api.EchoError(f"PR {number} was not opened by `pr open` (no mark): do not merge")
    if m.group(1) != info.get("headRefName"):
        raise api.EchoError(f"PR {number}: mark is for {m.group(1)}, the PR is from {info.get('headRefName')}: do not merge")
    print(f"PR {number}: opened by `pr open` (branch {m.group(1)})")


def push_guard(api, payload) -> None:
    """core:git-pre-push: branches are pushed only by `pr open`. main and the role branches (dev, staging), tags and
    deletions pass; a guard that cannot read the branches guards only what it can."""
    import os
    if os.environ.get(PUSH_ENV) == "1":
        return
    shared = {f"refs/heads/{branches.main(api)}"}
    for which in branches.ROLES:
        try:
            shared.add(f"refs/heads/{branches.role(api, which)}")
        except api.EchoError:
            pass
    blocked = []
    for line in payload.get("stdin", "").splitlines():
        parts = line.split()
        if len(parts) != 4 or set(parts[1]) == {"0"} or parts[2] in shared or parts[2].startswith("refs/tags/"):
            continue
        blocked.append(parts[2].removeprefix("refs/heads/"))
    if blocked:
        raise api.Refuse(f"push of {', '.join(blocked)} only through "
                         "`python _echo/client/echo.py pr open --title ... --body ...`")


def release_branch(api, payload) -> None:
    """core:release: echo is released from the staging branch only."""
    staging = branches.role(api, "staging")
    if payload["branch"] != staging:
        raise api.Refuse(f"echo is released from the staging branch {staging}, "
                         f"not {payload['branch'] or 'a detached HEAD'}")


# commands -----------------------------------------------------------------------------------------------------------

def cmd_start(api, argv) -> int:
    ap = argparse.ArgumentParser(prog="pr start")
    ap.add_argument("task")
    ap.add_argument("--branch")
    ap.add_argument("--base")
    a = ap.parse_args(argv)
    start(api, a.task, a.branch, a.base)
    return 0


def cmd_open(api, argv) -> int:
    ap = argparse.ArgumentParser(prog="pr open")
    ap.add_argument("--title", required=True)
    ap.add_argument("--body", default="")
    ap.add_argument("--draft", action="store_true")
    ap.add_argument("--base")
    a = ap.parse_args(argv)
    open_pr(api, a.title, a.body, a.draft, a.base)
    return 0


def cmd_verify(api, argv) -> int:
    ap = argparse.ArgumentParser(prog="pr verify")
    ap.add_argument("number")
    verify(api, ap.parse_args(argv).number)
    return 0
