"""Slots: N prepared git worktrees that tasks reserve. Run through `python _echo/echo.py run slots ...`.

  init                         create the missing slots (prepared worktrees), detached at the main branch
  status                       list slots and who holds them
  reserve TASK [--branch B]    take a free slot, start branch B (default task/TASK) from the current main
  release [--slot N] [--force] free a slot without a PR; the branch stays
  after-pr                     bound to `echo:post-pr`: a PR opened from a slot frees it

Slots live next to the repo: <repo>/../<repo-name>.slots/<n>. Their count is a line `echo-slots: N` in the
root CLAUDE.md or AGENTS.md (default 3). Who holds a slot is kept in <git-common-dir>/echo-slots/<n>.json.
`pr start` (the `pr` bundle) calls `reserve`; `pr open` from a slot frees it through `after-pr`.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_COUNT = 3
COUNT_RE = re.compile(r"^\s*echo-slots:\s*(\d+)\s*$", re.M)
TASK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


class SlotError(Exception):
    pass


def git(*args: str, cwd: Path, check: bool = True) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    if check and r.returncode != 0:
        raise SlotError(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


class Repo:
    def __init__(self, cwd: Path):
        self.cwd = cwd
        first = git("worktree", "list", "--porcelain", cwd=cwd).splitlines()[0]
        self.main = Path(first.split(" ", 1)[1])
        self.common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=cwd))
        self.state = self.common / "echo-slots"
        self.root = self.main.parent / f"{self.main.name}.slots"

    def count(self) -> int:
        found = set()
        for name in ("CLAUDE.md", "AGENTS.md"):
            p = self.main / name
            if p.exists():
                found.update(int(m) for m in COUNT_RE.findall(p.read_text(encoding="utf-8-sig")))
        if len(found) > 1:
            raise SlotError(f"CLAUDE.md / AGENTS.md disagree on echo-slots: {sorted(found)}")
        return found.pop() if found else DEFAULT_COUNT

    def path(self, n: int) -> Path:
        return self.root / str(n)

    def lock(self, n: int) -> Path:
        return self.state / f"{n}.json"

    def holder(self, n: int) -> dict | None:
        p = self.lock(n)
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def has_origin(self) -> bool:
        return "origin" in git("remote", cwd=self.main).split()

    def main_branch(self) -> str:
        head = git("symbolic-ref", "--short", "refs/remotes/origin/HEAD", cwd=self.main, check=False)
        if head:
            return head.split("/", 1)[1]
        for name in ("main", "master"):
            if git("rev-parse", "--verify", "--quiet", f"refs/heads/{name}", cwd=self.main, check=False):
                return name
        return git("branch", "--show-current", cwd=self.main)

    def base(self, fetch: bool = True) -> str:
        branch = self.main_branch()
        if not self.has_origin():
            return branch
        if fetch:
            git("fetch", "-q", "origin", branch, cwd=self.main)
        return f"origin/{branch}"

    def worktrees(self) -> set[Path]:
        lines = git("worktree", "list", "--porcelain", cwd=self.main).splitlines()
        return {Path(l.split(" ", 1)[1]).resolve() for l in lines if l.startswith("worktree ")}

    def ensure(self, n: int, base: str) -> Path:
        p = self.path(n)
        if p.resolve() in self.worktrees():
            return p
        if p.exists():
            raise SlotError(f"{p} exists but is not a worktree of this repo")
        self.root.mkdir(parents=True, exist_ok=True)
        git("worktree", "add", "-q", "--detach", str(p), base, cwd=self.main)
        return p

    def current(self) -> int:
        top = Path(git("rev-parse", "--show-toplevel", cwd=self.cwd)).resolve()
        if top.parent != self.root.resolve() or not top.name.isdigit():
            raise SlotError(f"not inside a slot: {top} (slots are in {self.root})")
        return int(top.name)


def _dirty(path: Path) -> bool:
    return bool(git("status", "--porcelain", cwd=path))


def init(repo: Repo) -> None:
    base = repo.base()
    for n in range(1, repo.count() + 1):
        print(f"slot {n}: {repo.ensure(n, base)}")


def status(repo: Repo) -> None:
    for n in range(1, repo.count() + 1):
        h = repo.holder(n)
        where = repo.path(n) if repo.path(n).exists() else "(not created)"
        who = f"reserved: {h['task']} on {h['branch']} since {h['time']}" if h else "free"
        print(f"slot {n}: {who}  {where}")


def reserve(repo: Repo, task: str, branch: str | None) -> None:
    if not TASK_RE.match(task):
        raise SlotError(f"bad task name {task!r}: letters, digits, . _ - /")
    branch = branch or f"task/{task}"
    base = repo.base()
    repo.state.mkdir(parents=True, exist_ok=True)
    skipped = []
    for n in range(1, repo.count() + 1):
        try:
            fd = os.open(repo.lock(n), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            continue
        try:
            path = repo.ensure(n, base)
            if _dirty(path):
                skipped.append(f"slot {n} has uncommitted changes")
                raise SlotError("dirty")
            git("switch", "-q", "-c", branch, base, cwd=path)
        except SlotError as e:
            os.close(fd)
            repo.lock(n).unlink()
            if str(e) == "dirty":
                continue
            raise
        info = {"task": task, "branch": branch, "base": base, "time": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        os.write(fd, json.dumps(info).encode("utf-8"))
        os.close(fd)
        print(f"reserved slot {n} for {task}: branch {branch} from {base}")
        print(f"work only in: {path}")
        return
    taken = ", ".join(f"{n}: {repo.holder(n)['task']}" for n in range(1, repo.count() + 1) if repo.holder(n))
    raise SlotError("all slots are taken, the task cannot start now"
                    + (f" ({taken})" if taken else "") + ("; " + "; ".join(skipped) if skipped else ""))


def release(repo: Repo, n: int, force: bool, delete_branch: bool = False) -> None:
    h = repo.holder(n)
    if h is None:
        raise SlotError(f"slot {n} is not reserved")
    path = repo.path(n)
    if path.exists():
        if _dirty(path):
            if not force:
                raise SlotError(f"slot {n} has uncommitted changes; commit them or use --force to discard")
            git("reset", "-q", "--hard", cwd=path)
            git("clean", "-q", "-fd", cwd=path)
        git("switch", "-q", "--detach", cwd=path)
        if delete_branch:
            git("branch", "-q", "-D", h["branch"], cwd=path)
    repo.lock(n).unlink()
    print(f"released slot {n}" + ("" if delete_branch else f"; branch {h['branch']} kept"))


def after_pr(repo: Repo) -> None:
    """`echo:post-pr`: a PR opened from a slot frees it and deletes the local branch (it lives on the remote)."""
    try:
        n = repo.current()
    except SlotError:
        return
    if repo.holder(n) is not None:
        release(repo, n, force=False, delete_branch=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="slots")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("status")
    s = sub.add_parser("reserve"); s.add_argument("task"); s.add_argument("--branch")
    s = sub.add_parser("release"); s.add_argument("--slot", type=int); s.add_argument("--force", action="store_true")
    sub.add_parser("after-pr")
    args = p.parse_args(argv)
    try:
        repo = Repo(Path.cwd())
        if args.cmd == "init":
            init(repo)
        elif args.cmd == "status":
            status(repo)
        elif args.cmd == "reserve":
            reserve(repo, args.task, args.branch)
        elif args.cmd == "after-pr":
            after_pr(repo)
        else:
            release(repo, args.slot or repo.current(), args.force)
    except SlotError as e:
        print(f"slots: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
