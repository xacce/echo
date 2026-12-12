"""Triggers: `_echo/triggers.txt` binds scripts to triggers; `echo.py trigger run` runs them.

Line format: `TRIGGER SCRIPT [ARG ...]`, shell-quoted; SCRIPT is relative to `_echo/`. `#` starts a comment.
Triggers: `git:<hook>` (run by hook stubs) and `echo:<event>` (run by echo scripts, e.g. `echo:pre-pr`).
A script gets its binding args, then the trigger's own args (git hook args), and the trigger's stdin.
Exit code 0 is OK; anything else is an error, and the script's output is the error text.
"""
import os
import shlex
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .errors import EchoError
from .project import write_text

GIT_HOOKS = (
    "applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit", "pre-merge-commit", "prepare-commit-msg",
    "commit-msg", "post-commit", "pre-rebase", "post-checkout", "post-merge", "pre-push", "post-rewrite",
    "reference-transaction", "push-to-checkout", "pre-auto-gc", "fsmonitor-watchman", "post-index-change",
)
STDIN_HOOKS = ("pre-push", "post-rewrite", "reference-transaction")
ECHO_EVENTS = ("pre-pr", "post-pr", "slot-created", "slot-reserved", "slot-released", "task-created", "task-changed",
               "finding-added", "task-pre-move", "task-moved", "knowledge-changed", "merged-dev",  # by bundle scripts
               # run by the core; never by git
               "dictionary-changed", "bundles-changed", "new-version", "version-published",
               "status")  # run by `echo.py status`: its scripts print a report (docs/design/status.md)
STUB_MARK = "# echo: trigger stub"
# echo's own hooks, stubbed whether bound or not (not into the team's tracked hooks: `wanted_hooks`). Each compares
# the bundle state of HEAD (`git ls-tree`, `bundle_paths`) with the last one seen in this worktree (`SEEN`, a git path)
# and, when it differs or none was seen, fires echo:bundles-changed as `bundle install|upgrade|remove` does; the state is
# written once every script passed, so a failure fires again next time. Its scripts must be idempotent. A state, not a
# range: a squash merge, a rebase, an amend count by what HEAD holds after. A run claims `SEEN.lock` (O_EXCL): a
# parallel one skips. No hook runs on `reset --hard` or a fresh clone: echo's commands run the same check
# (`fire_if_bundles_changed`).
CORE_HOOKS = (
    "post-merge",  # a pull or merge; a rebase pull that fast-forwards
    "post-checkout",  # a branch checkout, a rebase's onto; a file checkout leaves HEAD and so the state as it was
    "post-commit",  # any commit: the one that concludes a conflicted merge, a squash, a rebase's replayed commits
)
SEEN = "echo-bundles-seen"
STALE_LOCK = 3600  # seconds: a lock this old is a run that died (the stub's shell never takes one over)


@dataclass(frozen=True)
class Binding:
    trigger: str
    script: str
    args: tuple[str, ...] = ()

    def line(self) -> str:
        return shlex.join([self.trigger, self.script, *self.args])


def check_trigger(name: str) -> None:
    kind, _, hook = name.partition(":")
    if not (kind == "git" and hook in GIT_HOOKS or kind == "echo" and hook in ECHO_EVENTS):
        raise EchoError(f"unknown trigger {name!r} (supported: git:<hook>, e.g. git:pre-commit; "
                        f"{', '.join('echo:' + e for e in ECHO_EVENTS)})")


def script_path(project, script: str) -> Path:
    p = (project.echo_dir / script).resolve()
    if project.echo_dir.resolve() not in p.parents or p.suffix != ".py":
        raise EchoError(f"script must be a .py file inside _echo/: {script!r}")
    return p


def script_env(project, trigger: str) -> dict:
    return {**os.environ, "ECHO_TRIGGER": trigger, "ECHO_ROOT": str(project.root),
            "ECHO_PROJECT": str(project.root), "PYTHONIOENCODING": "utf-8"}


def load(project) -> list[Binding]:
    if not project.triggers_path.exists():
        return []
    out = []
    for n, raw in enumerate(project.triggers_path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            parts = shlex.split(line)
        except ValueError as e:
            raise EchoError(f"_echo/triggers.txt:{n}: {e}")
        if len(parts) < 2:
            raise EchoError(f"_echo/triggers.txt:{n}: expected `TRIGGER SCRIPT [ARG ...]`")
        if parts[0].partition(":")[0] not in ("git", "echo"):
            check_trigger(parts[0])
        # a name this echo does not know may come from a newer echo (a slot on a newer branch): kept, never fired
        out.append(Binding(parts[0], parts[1], tuple(parts[2:])))
    return out


def save(project, bindings: list[Binding]) -> None:
    write_text(project.triggers_path, "".join(b.line() + "\n" for b in bindings))


def add(project, binding: Binding) -> bool:
    check_trigger(binding.trigger)
    script_path(project, binding.script)
    bindings = load(project)
    if binding in bindings:
        return False
    save(project, bindings + [binding])
    return True


def remove(project, binding: Binding) -> bool:
    bindings = load(project)
    if binding not in bindings:
        return False
    save(project, [b for b in bindings if b != binding])
    return True


def run(project, trigger: str, hook_args: list[str], stdin: bytes = b"") -> list[str]:
    """Runs every script bound to the trigger; returns the error texts of the failed ones."""
    check_trigger(trigger)
    env = script_env(project, trigger)
    errors = []
    for b in [b for b in load(project) if b.trigger == trigger]:
        path = script_path(project, b.script)
        if not path.exists():
            errors.append(f"{b.script}: script not found")
            continue
        r = subprocess.run([sys.executable, str(path), *b.args, *hook_args], cwd=project.root, input=stdin,
                           capture_output=True, env=env)
        if r.returncode != 0:
            out = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
            errors.append(f"{b.script}: {out or f'exit code {r.returncode}'}")
    return errors


def git_path(project, name: str) -> Path:
    """`git rev-parse --git-path NAME`, absolute (no `--path-format`: git before 2.31 lacks it)."""
    r = subprocess.run(["git", "-C", str(project.root), "rev-parse", "--git-path", name],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise EchoError(f"git rev-parse: {r.stderr.strip()}")
    p = Path(r.stdout.strip())
    return p if p.is_absolute() else project.root / p


def hooks_dir(project) -> Path:
    return git_path(project, "hooks")


def bundle_paths(project) -> list[str]:
    """What echo:bundles-changed watches: the bundle record and the bundle sources `install` copies."""
    return [p.relative_to(project.root).as_posix() for p in (project.bundles_path, project.echo_dir / "bundles")]


def _claim(lock: Path) -> bool:
    for _ in range(2):
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime < STALE_LOCK:
                    return False
                lock.unlink()
            except FileNotFoundError:
                pass
    return False


def _bundles_state(project) -> tuple[Path, str] | None:
    """(the state file of this worktree, the bundle state of HEAD); None with no echo installed (as the stub), out
    of a git checkout or with no commit yet."""
    if not (project.echo_dir / "echo.py").exists():
        return None
    try:
        return git_path(project, SEEN), _git(project.root, "ls-tree", "HEAD", "--", *bundle_paths(project)).rstrip("\n")
    except EchoError:
        return None


def bundles_changed(project) -> bool:
    """The bundle state of HEAD differs from the last one this worktree saw, or none was seen: two git calls."""
    st = _bundles_state(project)
    return st is not None and not (st[0].exists() and st[0].read_text(encoding="utf-8").rstrip("\n") == st[1])


def fire_if_bundles_changed(project) -> list[str]:
    """The stubs' check in Python, for what runs no hook (`reset --hard`, a fresh clone, the team's hooks): the
    bundle state of HEAD differs from the last one seen in this worktree (or none was seen) -> echo:bundles-changed;
    once every script passed the state is seen. Returns the error texts (a bad triggers.txt is one), never raises
    them. The value is byte for byte the stubs' one; a run already going (the lock) is left to finish."""
    if not bundles_changed(project):
        return []
    seen, now = _bundles_state(project)
    lock = seen.with_name(SEEN + ".lock")
    if not _claim(lock):
        return []
    try:
        try:
            errors = run(project, "echo:bundles-changed", [])
        except EchoError as e:  # triggers.txt cannot be read: not seen, so it fires again once fixed
            errors = [str(e)]
        if not errors:
            write_text(seen, now + "\n")
        return errors
    finally:
        lock.unlink(missing_ok=True)


def _stub(project, hook: str) -> str:
    python = Path(sys.executable).as_posix()
    # a post- hook cannot undo what git did; its failure would only fail the command (checkout, worktree add)
    rc = "0" if hook.startswith("post-") else "$rc"
    echo = f'"{python}" "$top/_echo/echo.py" --root "$top" trigger run'
    cmd = f'{echo} "git:$hook" -- "$@"'
    if hook in STDIN_HOOKS:
        local = ('  in="$(mktemp)"; cat > "$in"\n'
                 '  "$here/$hook.local" "$@" < "$in" || { rc=$?; rm -f "$in"; exit $rc; }\n')
        tail = (f'if [ -n "$in" ]; then {cmd} < "$in"; else {cmd}; fi\n'
                f'rc=$?; [ -n "$in" ] && rm -f "$in"; exit {rc}\n')
    elif hook in CORE_HOOKS:
        local = '  "$here/$hook.local" "$@" || exit $?\n'
        # the same-state path is shell only: python starts for a binding of this hook or a state not seen yet.
        # ls-tree, not rev-parse HEAD:<path>: a path HEAD lacks is no entry (rev-parse fails on it); no HEAD fails.
        # --git-path is relative to $top unless absolute (a linked worktree's); `set -C`: the lock is O_EXCL
        paths = shlex.join(bundle_paths(project))
        tail = (f'if grep -Eq "^[[:space:]]*git:$hook([[:space:]]|$)" "$top/_echo/triggers.txt" 2>/dev/null; then\n'
                f'  {cmd} || echo "echo: git:$hook failed (ignored)" >&2\nfi\n'
                f'seen="$(git -C "$top" rev-parse --git-path {SEEN} 2>/dev/null)" || exit 0\n'
                'case "$seen" in /*|[A-Za-z]:*) ;; *) seen="$top/$seen" ;; esac\n'
                f'if now="$(git -C "$top" ls-tree HEAD -- {paths} 2>/dev/null)" &&\n'
                '  { [ ! -f "$seen" ] || [ "$now" != "$(cat "$seen")" ]; } &&\n'
                '  ( set -C; : > "$seen.lock" ) 2>/dev/null; then\n'
                f'  if {echo} echo:bundles-changed; then printf \'%s\\n\' "$now" > "$seen"\n'
                '  else echo "echo: echo:bundles-changed failed (ignored)" >&2; fi\n'
                '  rm -f "$seen.lock"\nfi\n'
                'exit 0\n')
    else:
        local = '  "$here/$hook.local" "$@" || exit $?\n'
        tail = f'exec {cmd}\n' if rc == "$rc" else f'{cmd} || echo "echo: git:$hook failed (ignored)" >&2\nexit 0\n'
    return ("#!/bin/sh\n"
            f"{STUB_MARK}, written by `echo.py trigger install`. Your own hook goes to {hook}.local.\n"
            'hook="$(basename "$0")"; here="$(dirname "$0")"; in=""\n'
            'if [ -x "$here/$hook.local" ]; then\n' + local + "fi\n"
            f'top="$(git rev-parse --show-toplevel)" || exit {rc if rc == "0" else 1}\n'
            '[ -f "$top/_echo/echo.py" ] || exit 0\n' + tail)


def _is_stub(path: Path) -> bool:
    return path.exists() and STUB_MARK in path.read_text(encoding="utf-8", errors="replace")


def wanted_hooks(project) -> list[str]:
    bound = {b.trigger.split(":", 1)[1] for b in load(project) if b.trigger.startswith("git:")}
    # the team's tracked hooks (core.hooksPath) get a stub only for a hook a trigger binds, never echo's own unasked
    return sorted(bound if team_hooks(project) else {*CORE_HOOKS, *bound})


def missing_hooks(project) -> list[str]:
    if project.private and team_hooks(project):
        return []
    d = hooks_dir(project)
    return [h for h in wanted_hooks(project) if not _is_stub(d / h)]


def _git(cwd: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise EchoError(f"git {args[0]}: {r.stderr.strip()}")
    return r.stdout


def team_hooks(project) -> bool:
    """core.hooksPath points at files tracked in a worktree of this repo: stubs there would reach the team."""
    d = hooks_dir(project).resolve()
    common = Path(_git(project.root, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()).resolve()
    if d == common or common in d.parents:
        return False
    for line in _git(project.root, "worktree", "list", "--porcelain").splitlines():
        tree = Path(line[len("worktree "):]).resolve() if line.startswith("worktree ") else None
        if tree and (d == tree or tree in d.parents):
            ignored = subprocess.run(["git", "-C", str(tree), "check-ignore", "-q", str(d / "pre-commit")])
            return ignored.returncode != 0
    return False


def install_hooks(project) -> list[str]:
    """Writes stubs for every hook in triggers.txt and echo's own (`CORE_HOOKS`). An existing foreign hook is kept
    as `<hook>.local`.
    Private mode writes none into the team's hooks (see `team_hooks`)."""
    if project.private and team_hooks(project):
        return []
    d = hooks_dir(project)
    d.mkdir(parents=True, exist_ok=True)
    done = []
    for hook in wanted_hooks(project):
        path = d / hook
        if path.exists() and not _is_stub(path):
            local = d / f"{hook}.local"
            if local.exists():
                raise EchoError(f"{path} is not an echo stub and {local.name} already exists; merge them by hand")
            path.rename(local)
        path.write_text(_stub(project, hook), encoding="utf-8", newline="\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        done.append(hook)
    return done
