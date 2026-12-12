"""Branches and pull requests. Run through `python _echo/echo.py run pr ...`.

  start TASK [--branch B] [--base BASE]
                                   start branch B (default task/TASK) from the current dev branch (or BASE); with the
                                   slots bundle installed, reserve a slot for it instead. A branch B that exists on
                                   origin is continued. BASE is remembered as the branch's PR base.
  open --title T [--body B] [--draft] [--base BASE]
                                   on a task branch: run the `echo:pre-pr` checks, push, open the PR (gh) into
                                   BASE (default: the base given to `start`, else the dev branch) with the PR mark, run
                                   `echo:post-pr`; on an existing PR only push
  verify NUMBER                    the PR was opened by `open` (its mark matches its branch); for whoever merges

Pushes of branches pass the pre-push check only when `open` makes them (it sets ECHO_PR_PUSH=1).
Dev branch: `{"branches": {"dev": "NAME", "staging": "NAME"}}` in _echo/config.json (both default to the main
branch).
gh account: `{"pr": {"gh_user": "NAME"}}` in the main checkout's _echo/config.json makes every gh call (and the push)
act as NAME (GH_TOKEN from `gh auth token -u NAME`) without switching the user's active account; checked before
anything is pushed.
Scripts on `echo:pre-pr` / `echo:post-pr` get ECHO_PR_BRANCH, ECHO_PR_BASE (and ECHO_PR_URL after).
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import gh_account  # noqa: E402
from gh_account import gh  # noqa: E402

PUSH_ENV = "ECHO_PR_PUSH"
MARK_RE = re.compile(r"<!-- echo-pr: branch=(\S+) -->")
TASK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


class PrError(Exception):
    pass


def git(*args: str, cwd: Path, check: bool = True) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    if check and r.returncode != 0:
        raise PrError(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def require_core() -> None:
    """The bundles read the dev and staging branches through echo's core; an older core lacks that."""
    from echo_lib import gitinfo
    from echo_lib.project import Project
    if not (hasattr(Project, "branch") and hasattr(gitinfo, "main_branch") and hasattr(gitinfo, "fetch_branch")):
        raise PrError("echo's core is older than this bundle: `python echo.py install <project>` first, then "
                      "`python _echo/echo.py bundle upgrade`")


def main_branch(cwd: Path) -> str:
    require_core()
    from echo_lib import gitinfo
    return gitinfo.main_branch(gh_account.main_checkout(cwd))


def project_branch(cwd: Path, which: str) -> str:
    """`dev` or `staging` of the project (`branches` in _echo/config.json of the main checkout; default: the main
    branch). The one place the bundles read them from."""
    require_core()
    from echo_lib.errors import EchoError
    from echo_lib.project import Project
    try:
        return Project(gh_account.main_checkout(cwd)).branch(which)
    except EchoError as e:
        raise PrError(str(e))


def base(cwd: Path, fetch: bool = True) -> str:
    """What branches start from and PRs go into by default: the dev branch (origin's copy when there is origin)."""
    from echo_lib import gitinfo
    from echo_lib.errors import EchoError
    branch = project_branch(cwd, "dev")
    if "origin" not in git("remote", cwd=cwd).split():
        return branch
    if fetch:
        try:
            return gitinfo.fetch_branch(gh_account.main_checkout(cwd), branch)
        except EchoError as e:
            raise PrError(str(e))
    return f"origin/{branch}"


def mark(branch: str) -> str:
    return f"<!-- echo-pr: branch={branch} -->"


def slot_reservation(top: Path) -> dict:
    """The reservation the PR is opened from, for `echo:post-pr`: a delayed release must not free the next owner's
    slot. Empty for an ordinary checkout, an older core or an unreadable holder (`after_pr` says so then)."""
    try:
        from echo_lib import slots
        slot = slots.containing(top)
        if slot is None:
            return {}
        ident = slot.identity(slot.read())
        return {"ECHO_SLOT_EXPECT": ident} if ident else {}
    except Exception:  # noqa: BLE001 - the PR still opens; post-pr refuses to guess without the id
        return {}


def run_trigger(top: Path, trigger: str, env: dict) -> list[str]:
    from echo_lib import triggers
    from echo_lib.project import Project
    os.environ.update(env)
    return triggers.run(Project(top), trigger, [])


def has_origin(cwd: Path) -> bool:
    return "origin" in git("remote", cwd=cwd).split()


def start(cwd: Path, task: str, branch: str | None, base_branch: str | None = None) -> int:
    if (HERE / "slots.py").exists():
        return subprocess.run([sys.executable, str(HERE / "slots.py"), "reserve", task,
                               *(["--branch", branch] if branch else []),
                               *(["--base", base_branch] if base_branch else [])], cwd=cwd).returncode
    if not TASK_RE.match(task):
        raise PrError(f"bad task name {task!r}: letters, digits, . _ - /")
    branch = branch or f"task/{task}"
    if git("status", "--porcelain", "--untracked-files=no", cwd=cwd):
        raise PrError("uncommitted changes: commit or stash them first")
    if base_branch:
        b = base_branch
        if has_origin(cwd):
            git("fetch", "-q", "origin", base_branch, cwd=cwd)
            b = f"origin/{base_branch}"
    else:
        b = base(cwd)
    if has_origin(cwd) and git("ls-remote", "--heads", "origin", branch, cwd=cwd, check=False):
        git("fetch", "-q", "origin", branch, cwd=cwd)
        git("switch", "-q", "-C", branch, f"origin/{branch}", cwd=cwd)
        print(f"branch {branch} continued from origin/{branch}")
    else:
        git("switch", "-q", "-c", branch, b, cwd=cwd)
        print(f"branch {branch} from {b}")
    if base_branch:
        git("config", f"branch.{branch}.echo-base", base_branch, cwd=cwd)
    return 0


def open_pr(cwd: Path, title: str, body: str, draft: bool, into: str | None = None) -> int:
    top = Path(git("rev-parse", "--show-toplevel", cwd=cwd))
    branch, dev = git("branch", "--show-current", cwd=top), project_branch(top, "dev")
    if not branch or branch in {dev, main_branch(top)}:
        raise PrError(f"not on a task branch (on {branch or 'a detached HEAD'}): `pr start <task>` first")
    if git("status", "--porcelain", "--untracked-files=no", cwd=top):
        raise PrError("uncommitted changes: commit them first")
    into = into or git("config", f"branch.{branch}.echo-base", cwd=top, check=False) or dev
    if into == dev:
        b = base(top)
    elif has_origin(top):
        git("fetch", "-q", "origin", into, cwd=top)
        b = f"origin/{into}"
    else:
        b = into
    if git("rev-list", "--count", f"{b}..HEAD", cwd=top) == "0":
        raise PrError(f"no commits on {branch} since {b}")
    gh_env = gh_account.env(top)
    env = {"ECHO_PR_BRANCH": branch, "ECHO_PR_BASE": b}
    errors = run_trigger(top, "echo:pre-pr", env)
    if errors:
        raise PrError("PR not opened. Do what the checks say, then run `pr open` again:\n\n" + "\n\n".join(errors))
    push = subprocess.run(["git", "push", "-q", "-u", "origin", branch], cwd=top, capture_output=True, text=True,
                          encoding="utf-8", env={**gh_env, PUSH_ENV: "1"})
    if push.returncode != 0:
        raise PrError(f"push failed: {(push.stderr or push.stdout).strip()}")
    view = subprocess.run([*gh(), "pr", "view", branch, "--json", "url,state"], cwd=top, capture_output=True,
                          text=True, encoding="utf-8", env=gh_env)
    if view.returncode != 0 and "no pull requests found" not in (view.stderr + view.stdout).lower():
        raise PrError(f"pushed, but gh cannot read the PR of {branch}: {(view.stderr or view.stdout).strip()}")
    if view.returncode == 0 and json.loads(view.stdout).get("state") == "OPEN":
        print(f"pushed to the open PR {json.loads(view.stdout)['url']}")
        return 0
    body = f"{body.rstrip()}\n\n{mark(branch)}".lstrip()
    cmd = [*gh(), "pr", "create", "--base", into, "--head", branch, "--title", title, "--body", body]
    r = subprocess.run(cmd + (["--draft"] if draft else []), cwd=top, capture_output=True, text=True, encoding="utf-8",
                       env=gh_env)
    if r.returncode != 0:
        raise PrError(f"PR not created: {(r.stderr or r.stdout).strip()}")
    url = r.stdout.strip()
    print(url)
    errors = run_trigger(top, "echo:post-pr", {**env, "ECHO_PR_URL": url, **slot_reservation(top)})
    if errors:
        raise PrError("PR opened, but echo:post-pr failed:\n\n" + "\n\n".join(errors))
    return 0


def verify(cwd: Path, number: str) -> int:
    r = subprocess.run([*gh(), "pr", "view", number, "--json", "body,headRefName"], cwd=cwd,
                       capture_output=True, text=True, encoding="utf-8", env=gh_account.env(cwd))
    if r.returncode != 0:
        raise PrError(f"cannot read PR {number}: {(r.stderr or r.stdout).strip()}")
    info = json.loads(r.stdout)
    m = MARK_RE.search(info.get("body") or "")
    if not m:
        raise PrError(f"PR {number} was not opened by `pr open` (no mark): do not merge")
    if m.group(1) != info.get("headRefName"):
        raise PrError(f"PR {number}: mark is for {m.group(1)}, the PR is from {info.get('headRefName')}: do not merge")
    print(f"PR {number}: opened by `pr open` (branch {m.group(1)})")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="pr")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start"); s.add_argument("task"); s.add_argument("--branch"); s.add_argument("--base")
    s = sub.add_parser("open"); s.add_argument("--title", required=True); s.add_argument("--body", default="")
    s.add_argument("--draft", action="store_true"); s.add_argument("--base")
    s = sub.add_parser("verify"); s.add_argument("number")
    args = p.parse_args(argv)
    cwd = Path.cwd()
    try:
        if args.cmd == "start":
            return start(cwd, args.task, args.branch, args.base)
        if args.cmd == "open":
            return open_pr(cwd, args.title, args.body, args.draft, args.base)
        return verify(cwd, args.number)
    except (PrError, gh_account.GhError) as e:
        print(f"pr: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
