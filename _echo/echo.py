"""echo: project rules for agents: areas, tags, triggers, checks, bundles. Run `python echo.py -h`.

Knowledge by area and tag is the `catalog` bundle; its commands (`prompt`, `set`, `hint`, ...) are aliases of
`python _echo/echo.py run catalog ...`."""
import argparse
import json
import os
import subprocess
import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from echo_lib import bundles, changes, history, local, status, triggers, versions  # noqa: E402
from echo_lib import gitinfo  # noqa: E402
from echo_lib.errors import EchoError  # noqa: E402
from echo_lib.project import Project  # noqa: E402


def _git_root() -> Path:
    """The project of the cwd, by the one resolver every script uses (`gitinfo.worktree`)."""
    if not gitinfo.inside_worktree():
        raise EchoError("not inside a git repository (use --root)")
    return gitinfo.worktree()


def _project(root: Path | None) -> Project:
    """`--root` or the git toplevel of the cwd, absolute: the project's scripts are started in it, so a relative
    `--root` names the same files for them."""
    return Project((root or _git_root()).resolve())


def _mode_flags(s) -> None:
    g = s.add_mutually_exclusive_group()
    g.add_argument("--keep", dest="mode", action="store_const", const="keep", help="on conflict keep the project's version")
    g.add_argument("--take", dest="mode", action="store_const", const="take", help="on conflict take the bundle's version")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="echo", epilog=f"catalog bundle: {', '.join(CATALOG_COMMANDS)} "
                                "(`python _echo/echo.py run catalog -h`)")
    p.add_argument("--root", type=Path, help="project root (default: git toplevel of cwd)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("version", help="installed echo version and the version the project has migrated to; "
                       "`next`: the project's next version; `make`: make it on the staging branch "
                       "(echo:new-version, tag, push, echo:version-published); nothing to release: exit 3")
    s.add_argument("action", nargs="?", choices=["next", "make"])
    s.add_argument("--bump", choices=versions.BUMPS, help="semver: the bump (default: versioning.bump's script)")
    s = sub.add_parser("status", help="where work stands: in work, done and not in dev, in dev and not in a version, "
                       "and what holds it; bundles report through `echo:status` scripts (echo README: Status)")
    s.add_argument("--json", action="store_true", help="the same picture as JSON")
    s.add_argument("-v", "--verbose", action="store_true", help="add the units' links")
    s = sub.add_parser("migrations", help="print the pending echo migrations; exit 1 if any")
    s.add_argument("action", nargs="?", choices=["done"], help="mark them applied")
    for kind in ("area", "tag"):
        s = sub.add_parser(kind); s.add_argument("action", choices=["add", "remove", "describe"]); s.add_argument("name")
        s.add_argument("description", nargs="?", help=f"why an agent would take this {kind}, <= 50 chars"); s.add_argument("--ref")

    s = sub.add_parser("install"); s.add_argument("repo", type=Path); s.add_argument("--bundle", action="append", default=[])
    s.add_argument("--area", action="append", default=[], metavar="FROM=TO",
                   help="put the last --bundle's area FROM into the project's area TO (* = any area)")
    s.add_argument("--private", action="store_true", help="only you use echo in this repo: the team's files and "
                   "agents never see it")
    s = sub.add_parser("local", help="private mode: write this worktree's CLAUDE.local.md link and agent skills")
    s.add_argument("args", nargs=argparse.REMAINDER, help="git:post-checkout args; a file checkout (flag 0) is skipped")

    t = sub.add_parser("trigger").add_subparsers(dest="trigger_cmd", required=True)
    for name in ("add", "remove"):
        s = t.add_parser(name); s.add_argument("trigger"); s.add_argument("script", help="path inside _echo/, e.g. checks/x.py")
        s.add_argument("args", nargs=argparse.REMAINDER)
    t.add_parser("list")
    t.add_parser("install", help="write git hook stubs for the triggers in _echo/triggers.txt")
    t.add_parser("check", help="fire echo:bundles-changed if the bundles in HEAD differ from the last state this "
                 "worktree saw (every other echo command runs it first)")
    s = t.add_parser("run"); s.add_argument("trigger"); s.add_argument("args", nargs=argparse.REMAINDER)

    b = sub.add_parser("bundle").add_subparsers(dest="bundle_cmd", required=True)
    b.add_parser("list")
    b.add_parser("validate", help="check the bundle sources")
    s = b.add_parser("install"); s.add_argument("name"); _mode_flags(s)
    s.add_argument("--area", action="append", default=[], metavar="FROM=TO",
                   help="put the bundle's area FROM into the project's area TO (* = any area)")
    s = b.add_parser("upgrade"); s.add_argument("names", nargs="*"); _mode_flags(s)
    s = b.add_parser("remove"); s.add_argument("name"); _mode_flags(s)

    s = sub.add_parser("run", help="run _echo/scripts/NAME.py"); s.add_argument("name"); s.add_argument("args", nargs=argparse.REMAINDER)
    return p


CATALOG_COMMANDS = ("prompt", "validate", "build", "index", "migrate", "new", "set", "unset", "hint", "request",
                    "stats", "skill", "search", "keys", "layout", "hook")


def _catalog_alias(argv: list[str]) -> tuple[Path | None, list[str]] | None:
    """`echo.py [--root R] prompt ...` → (R, ["prompt", ...]); None when the command is not the catalog's."""
    root, i = None, 0
    while i < len(argv) and argv[i].startswith("--root"):
        if argv[i] == "--root" and i + 1 < len(argv):
            root, i = Path(argv[i + 1]), i + 2
        elif argv[i].startswith("--root="):
            root, i = Path(argv[i].split("=", 1)[1]), i + 1
        else:
            return None
    return (root, argv[i:]) if i < len(argv) and argv[i] in CATALOG_COMMANDS else None


def _bundles_check(proj) -> None:
    """What no git hook saw (`reset --hard`, a fresh clone, the team's hooksPath) fires on echo's next command."""
    for e in triggers.fire_if_bundles_changed(proj):
        print(f"echo: echo:bundles-changed failed: {e}", file=sys.stderr)


def _bundles_check_later(proj) -> None:
    """The agent's hook never waits for the scripts (its caller kills it, and the lock would stay): with a change
    pending it starts `trigger check` detached, says nothing, and the next echo command says a failure."""
    try:
        if not triggers.bundles_changed(proj):
            return
        flags = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
                 if os.name == "nt" else {"start_new_session": True})
        with warnings.catch_warnings():  # never waited for: its Popen dropped while it runs says nothing
            warnings.simplefilter("ignore", ResourceWarning)
            subprocess.Popen([sys.executable, str(proj.echo_dir / "echo.py"), "--root", str(proj.root), "trigger",
                              "check"], cwd=proj.root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, **flags)  # cwd: never the caller's folder, which it would hold
    except Exception:  # noqa: BLE001 - a hook never fails
        pass


def _script_env(proj, handoff: bool = True, encoding: bool = True) -> dict:
    """A started script's environment: its project root as cwd and ECHO_ROOT. `handoff` names the project in
    ECHO_PROJECT for a script that serves a selected project (the catalog, which may be a --root inside another
    repository); other scripts take their project from the cwd and are left without another's ECHO_PROJECT.
    `encoding` keeps PYTHONIOENCODING for the catalog and the hook; a general run script keeps the caller's own."""
    env = {**os.environ, "ECHO_ROOT": str(proj.root)}
    env.pop("ECHO_PROJECT", None)
    if handoff:
        env["ECHO_PROJECT"] = str(proj.root)
    if encoding:
        env["PYTHONIOENCODING"] = "utf-8"
    return env


def _run_catalog(root: Path | None, args: list[str]) -> int:
    proj = _project(root)
    _bundles_check(proj)
    script = proj.scripts_dir / "catalog.py"
    if not script.exists():
        raise EchoError(f"`{args[0]}` is a command of the catalog bundle, which is not installed: "
                        "`python _echo/echo.py bundle install catalog`")
    sys.stdout.flush()
    # the script reads its project from ECHO_PROJECT (the explicit --root) and its work tree from the cwd
    return subprocess.run([sys.executable, str(script), *args], env=_script_env(proj), cwd=str(proj.root)).returncode


def _hook(root: Path | None, args: list[str]) -> int:
    """An agent's hook (`hook session`): whatever goes wrong, nothing printed and exit 0. A hook that fails
    shows the person an error, and exit 2 on a prompt hook blocks their prompt."""
    try:
        proj = _project(root)
        _bundles_check_later(proj)
        script = proj.scripts_dir / "catalog.py"
        if script.exists():
            sys.stdout.flush()
            r = subprocess.run([sys.executable, str(script), *args], env=_script_env(proj), capture_output=True,
                               cwd=str(proj.root))
            if r.returncode == 0:
                sys.stdout.buffer.write(r.stdout)
    except Exception:  # noqa: BLE001 - a hook never fails
        pass
    return 0


def _rest(args: list[str]) -> list[str]:
    return args[1:] if args[:1] == ["--"] else args


def _dictionary(proj, args) -> None:
    if args.action == "remove":
        getattr(changes, f"{args.cmd}_remove")(proj, args.name, ref=args.ref)
        return
    if not args.description:
        raise EchoError(f"{args.cmd} {args.action} needs a description (<= 50 chars)")
    if args.action == "add":
        getattr(changes, f"{args.cmd}_add")(proj, args.name, args.description, ref=args.ref)
    else:
        changes.describe(proj, args.cmd, args.name, args.description, ref=args.ref)


def _trigger(proj, args) -> int:
    if args.trigger_cmd in ("add", "remove"):
        bd = triggers.Binding(args.trigger, args.script, tuple(_rest(args.args)))
        done = getattr(triggers, args.trigger_cmd)(proj, bd)
        print(("" if done else "unchanged: ") + f"{args.trigger_cmd} {bd.line()}")
        if done and args.trigger_cmd == "add":
            triggers.install_hooks(proj)
    elif args.trigger_cmd == "list":
        for bd in triggers.load(proj):
            print(bd.line())
    elif args.trigger_cmd == "install":
        print("hooks: " + (", ".join(triggers.install_hooks(proj)) or "(none)"))
    elif args.trigger_cmd == "check":
        _bundles_check(proj)
    else:
        stdin = b"" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.buffer.read()
        errors = triggers.run(proj, args.trigger, _rest(args.args), stdin)
        for e in errors:
            print(f"FAIL {e}\n")
        if errors:
            print(f"echo: {len(errors)} check(s) failed on {args.trigger}")
            return 1
    return 0


def _bundle(proj, args) -> int:
    src = bundles.source_dir()
    if args.bundle_cmd == "list":
        lines = bundles.status(proj, src)
    elif args.bundle_cmd == "validate":
        lines = bundles.validate(src)
        for line in lines:
            print(line)
        return 1 if lines else 0
    elif args.bundle_cmd == "install":
        lines = bundles.install(proj, src, args.name, args.mode, bundles.parse_mapping(args.area))
    elif args.bundle_cmd == "upgrade":
        lines = bundles.upgrade(proj, src, args.names or None, args.mode)
    else:
        lines = bundles.remove(proj, args.name, args.mode)
    for line in lines:
        print(line)
    return 0


def _migrations(proj, args) -> int:
    files = versions.pending(proj)
    if args.action == "done":
        old, new = versions.migrated(proj), versions.installed(proj)
        versions.set_migrated(proj, new)
        history.append_event(proj, "migrated", gitinfo.head_sha_or_none(proj.root), old=old, new=new)
        print(f"migrated to {new}")
        return 0
    if not files:
        print("no pending migrations")
        return 0
    print(f"Apply in order, then run `python _echo/echo.py migrations done` (echo {versions.migrated(proj)} -> "
          f"{versions.installed(proj)}):")
    for f in files:
        text = f.read_text(encoding="utf-8-sig").split("\n", 1)[1].strip()
        print(f"\n## {f.parent.name}/{f.name}\n{text}")
    return 1


def _version(proj, args) -> int:
    try:
        if args.action == "next":
            print(versions.next_version(proj, args.bump))
        elif args.action == "make":
            version, commit = versions.make(proj, args.bump)
            print(f"v{version} at {commit[:12]}")
    except versions.NothingToRelease as e:
        print(f"echo: {e}", file=sys.stderr)
        return versions.NOTHING_EXIT
    if not args.action:
        print(f"echo {versions.installed(proj) or '?'}, migrated to {versions.migrated(proj) or '?'}")
    return 0


def _run_script(proj, args) -> int:
    path = proj.scripts_dir / f"{args.name}.py"
    if not path.exists():
        raise EchoError(f"no script _echo/scripts/{args.name}.py")
    # only the catalog serves a selected project; the others take their project from the cwd (a stale ECHO_PROJECT
    # from another process must not decide it)
    return subprocess.run([sys.executable, str(path), *_rest(args.args)],
                          env=_script_env(proj, args.name == "catalog", encoding=args.name == "catalog"),
                          cwd=str(proj.root)).returncode


def run(args) -> int:
    if args.cmd == "install":
        from echo_lib.install import install
        for line in install(Path(__file__).resolve().parent, args.repo, args.bundle, args.private,
                            bundles.parse_mapping(args.area)):
            print(line)
        return 0
    proj = _project(args.root)
    if args.cmd == "trigger":  # the stubs' own call, and the check's: never a second check inside
        return _trigger(proj, args)
    if args.cmd == "run" and args.name == "catalog" and args.args[:1] == ["hook"]:
        _bundles_check_later(proj)  # the agent's hook (agents' index), as `_hook`
    else:
        _bundles_check(proj)
    if args.cmd == "migrations":
        return _migrations(proj, args)
    if args.cmd == "bundle":
        return _bundle(proj, args)
    if args.cmd == "run":
        return _run_script(proj, args)
    if args.cmd == "local":
        if _rest(args.args)[2:3] == ["0"]:
            return 0
        for f in local.ensure(proj):
            print(f"wrote {f}")
        return 0
    if args.cmd == "version":
        return _version(proj, args)
    if args.cmd == "status":
        data = status.collect(proj)
        print(json.dumps(data, ensure_ascii=False, indent=1) if args.json
              else "\n".join(status.render(data, args.verbose)))
        return 0
    elif args.cmd in ("area", "tag"):
        _dictionary(proj, args)
    return 0


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    argv = sys.argv[1:] if argv is None else argv
    try:
        alias = _catalog_alias(argv)
        if alias:
            return _hook(*alias) if alias[1][0] == "hook" else _run_catalog(*alias)
        return run(_parser().parse_args(argv))
    except EchoError as e:
        print(f"echo: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
