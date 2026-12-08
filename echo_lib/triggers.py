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
ECHO_EVENTS = ("pre-pr", "post-pr", "slot-created", "slot-reserved", "slot-released")  # run by bundle scripts, not by git
STUB_MARK = "# echo: trigger stub"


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


def _script_path(project, script: str) -> Path:
    p = (project.echo_dir / script).resolve()
    if project.echo_dir.resolve() not in p.parents or p.suffix != ".py":
        raise EchoError(f"script must be a .py file inside _echo/: {script!r}")
    return p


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
        check_trigger(parts[0])
        out.append(Binding(parts[0], parts[1], tuple(parts[2:])))
    return out


def save(project, bindings: list[Binding]) -> None:
    write_text(project.triggers_path, "".join(b.line() + "\n" for b in bindings))


def add(project, binding: Binding) -> bool:
    check_trigger(binding.trigger)
    _script_path(project, binding.script)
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
    env = {**os.environ, "ECHO_TRIGGER": trigger, "ECHO_ROOT": str(project.root), "PYTHONIOENCODING": "utf-8"}
    errors = []
    for b in [b for b in load(project) if b.trigger == trigger]:
        path = _script_path(project, b.script)
        if not path.exists():
            errors.append(f"{b.script}: script not found")
            continue
        r = subprocess.run([sys.executable, str(path), *b.args, *hook_args], cwd=project.root, input=stdin,
                           capture_output=True, env=env)
        if r.returncode != 0:
            out = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
            errors.append(f"{b.script}: {out or f'exit code {r.returncode}'}")
    return errors


def hooks_dir(project) -> Path:
    r = subprocess.run(["git", "-C", str(project.root), "rev-parse", "--git-path", "hooks"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise EchoError(f"git rev-parse: {r.stderr.strip()}")
    p = Path(r.stdout.strip())
    return p if p.is_absolute() else project.root / p


def _stub(hook: str) -> str:
    python = Path(sys.executable).as_posix()
    if hook in STDIN_HOOKS:
        local = ('  in="$(mktemp)"; cat > "$in"\n'
                 '  "$here/$hook.local" "$@" < "$in" || { rc=$?; rm -f "$in"; exit $rc; }\n')
        cmd = f'"{python}" "$top/_echo/echo.py" --root "$top" trigger run "git:$hook" -- "$@"'
        tail = (f'if [ -n "$in" ]; then {cmd} < "$in"; else {cmd}; fi\n'
                'rc=$?; [ -n "$in" ] && rm -f "$in"; exit $rc\n')
    else:
        local = '  "$here/$hook.local" "$@" || exit $?\n'
        tail = f'exec "{python}" "$top/_echo/echo.py" --root "$top" trigger run "git:$hook" -- "$@"\n'
    return ("#!/bin/sh\n"
            f"{STUB_MARK}, written by `echo.py trigger install`. Your own hook goes to {hook}.local.\n"
            'hook="$(basename "$0")"; here="$(dirname "$0")"; in=""\n'
            'if [ -x "$here/$hook.local" ]; then\n' + local + "fi\n"
            'top="$(git rev-parse --show-toplevel)" || exit 1\n'
            '[ -f "$top/_echo/echo.py" ] || exit 0\n' + tail)


def _is_stub(path: Path) -> bool:
    return path.exists() and STUB_MARK in path.read_text(encoding="utf-8", errors="replace")


def wanted_hooks(project) -> list[str]:
    return sorted({b.trigger.split(":", 1)[1] for b in load(project) if b.trigger.startswith("git:")})


def missing_hooks(project) -> list[str]:
    d = hooks_dir(project)
    return [h for h in wanted_hooks(project) if not _is_stub(d / h)]


def _in_worktree(project, d: Path) -> bool:
    """core.hooksPath points into the working tree: the hooks there are the team's tracked files."""
    r = subprocess.run(["git", "-C", str(project.root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                       capture_output=True, text=True)
    common, d, root = Path(r.stdout.strip()).resolve(), d.resolve(), project.root.resolve()
    return root in d.parents and common != d and common not in d.parents


def install_hooks(project) -> list[str]:
    """Writes stubs for every hook in triggers.txt. An existing foreign hook is kept as `<hook>.local`."""
    d = hooks_dir(project)
    if project.private and _in_worktree(project, d):
        raise EchoError(f"core.hooksPath is {d}, inside the repo: stubs there would reach the team; private mode "
                        "writes no hooks into it (point core.hooksPath outside the repo or unset it)")
    d.mkdir(parents=True, exist_ok=True)
    done = []
    for hook in wanted_hooks(project):
        path = d / hook
        if path.exists() and not _is_stub(path):
            local = d / f"{hook}.local"
            if local.exists():
                raise EchoError(f"{path} is not an echo stub and {local.name} already exists; merge them by hand")
            path.rename(local)
        path.write_text(_stub(hook), encoding="utf-8", newline="\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        done.append(hook)
    return done
