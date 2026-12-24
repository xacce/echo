"""echo client: `python _echo/client/echo.py <unit> <command> [args]`. No echo code is here: this file finds the set
the project runs on (echo.pin, or ECHO_BUILD) in ECHO_HOME and starts its core. The same file for every version.
`echo-install` writes it; nothing else does. In the echo repo, `python core/src/client.py --from <tree> <command>`
runs the tree's echo, and `--from <tree> echo-install <args>` its installer."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

CLIENT = 1
EXIT_MISSING = 3


def fail(message: str) -> None:
    print(f"echo: {message}", file=sys.stderr)
    sys.exit(EXIT_MISSING)


def git(*args: str) -> subprocess.CompletedProcess:
    """Git in UTF-8 (its paths are UTF-8, not the Windows locale), in C so its errors can be told apart, and with no
    console window under pythonw."""
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    env = {**os.environ, "LC_ALL": "C"}
    try:
        return subprocess.run(["git", *args], capture_output=True, encoding="utf-8", errors="replace", env=env,
                              **flags)
    except FileNotFoundError:
        fail("git not found")


NO_REPOSITORY = (
    "fatal: not a git repository (or any of the parent directories): ",
    "fatal: not a git repository (or any parent up to mount point ",
)


def no_repository(r: subprocess.CompletedProcess) -> bool:
    """Git failed to discover a repository in the current folder or any parent; an explicit repository error
    (`GIT_DIR`, a broken `.git`, dubious ownership) says `not a git repository: ...` and is not this."""
    if r.returncode == 0:
        return False
    lines = [line.strip().casefold() for line in (r.stderr or "").splitlines()]
    return any(line.startswith(NO_REPOSITORY) for line in lines)


def git_override() -> bool:
    """An explicit Git override selects the repository or worktree: never fall back to the client's project then."""
    return any(os.environ.get(name) for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"))


def fail_git(r: subprocess.CompletedProcess) -> None:
    detail = next((line.strip() for line in (r.stderr or "").splitlines() if line.strip()), "")
    fail(f"not in a git worktree: {detail}" if detail else "not in a git worktree")


def client_project() -> Path | None:
    """The project the installed client (<root>/_echo/client/echo.py) lies in, when it is a worktree of its own."""
    here = Path(__file__).resolve()
    if not (here.name == "echo.py" and here.parent.name == "client" and here.parent.parent.name == "_echo"):
        return None
    root = here.parent.parent.parent
    r = git("-C", str(root), "rev-parse", "--show-toplevel")
    if r.returncode == 0 and Path(r.stdout.strip()).resolve() == root:
        return root
    if r.returncode != 0 and not no_repository(r):
        fail_git(r)
    return None


def toplevel() -> Path:
    r = git("rev-parse", "--show-toplevel")
    if r.returncode == 0:
        return Path(r.stdout.strip())
    outside = no_repository(r)
    if not outside:
        # A git dir (e.g. inside .git) or a bare repository is a repository without a worktree: Git reports
        # --is-inside-work-tree as false with success. Any other failure is a repository error: fail closed.
        probe = git("rev-parse", "--is-inside-work-tree")
        if probe.returncode == 0 and probe.stdout.strip().casefold() == "false":
            outside = True
        else:
            fail_git(r)
    if not git_override():
        root = client_project()
        if root is not None:
            return root
    fail("not in a git worktree")


def studio_serve(argv: list[str]) -> bool:
    rest = argv[2:] if argv[:1] == ["--from"] and len(argv) >= 2 else argv
    return rest[:2] == ["studio", "serve"]


def capture_studio_log(argv: list[str], home: Path) -> None:
    """pythonw (autostart) starts `studio serve` with no stdout or stderr: open Studio's machine log before project
    discovery, so bootstrap failures (git missing, no worktree, missing pin or core) land there too."""
    if not studio_serve(argv) or (sys.stdout is not None and sys.stderr is not None):
        return
    log = home / "state" / "studio" / "log" / "studio.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        stream = open(log, "a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        return
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def common_dir(root: Path) -> Path:
    r = git("-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(r.stdout.strip())


def load_echo(src: Path) -> None:
    """Import the package `echo` from a core's src/ (a unit's src/ is its package's contents)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("echo", src / "__init__.py", submodule_search_locations=[str(src)])
    module = importlib.util.module_from_spec(spec)
    sys.modules["echo"] = module
    spec.loader.exec_module(module)


def main() -> None:
    sys.dont_write_bytecode = True
    argv = sys.argv[1:]
    home = Path(os.environ.get("ECHO_HOME") or Path.home() / ".echo")
    capture_studio_log(argv, home)
    root = toplevel()
    roots = [home / "store", common_dir(root) / "echo" / "build"]
    if argv[:1] == ["--from"]:
        if len(argv) < 2:
            fail("usage: --from <tree> <command> [args]")
        tree = Path(argv[1]).resolve()
        load_echo(tree / "core" / "src")  # the tree's own core builds the tree
        if argv[2:3] == ["echo-install"]:  # the tree's installer: the echo repo installs from a commit, no release
            from echo import install
            sys.exit(install.main(home, argv[3:]))
        from echo import boot
        if argv[2:3] == ["--publish"]:  # tree-internal `versions:published` entry, not a core command
            if len(argv) != 5:
                fail("usage: --from <tree> --publish VERSION COMMIT")
            sys.exit(boot.from_tree(root, tree, argv[3:], entry="echo.publish"))
        sys.exit(boot.from_tree(root, tree, argv[2:]))
    build = os.environ.get("ECHO_BUILD")
    if build:
        set_path = Path(build)
        doc = json.loads(set_path.read_text(encoding="utf-8"))
    else:
        pin = root / "_echo" / "client" / "echo.pin"
        if not pin.is_file():
            fail(f"no {pin.relative_to(root)}: run echo-install init")
        doc = json.loads(pin.read_text(encoding="utf-8"))
        if doc.get("client") != CLIENT:
            fail(f"echo.pin needs client {doc.get('client')}, this is {CLIENT}: run echo-install attach")
        key = json.dumps({"core": doc["core"], "units": doc["units"]}, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode("utf-8")
        set_path = next((r / "sets" / f"{hashlib.sha256(key).hexdigest()}.json" for r in roots
                         if (r / "sets" / f"{hashlib.sha256(key).hexdigest()}.json").is_file()), None)
        if set_path is None:
            fail("the pinned set is not installed: run echo-install attach")
    core = doc["core"]["hash"]
    core_py = next((r / "core" / core / "py" for r in roots if (r / "core" / core / "py").is_dir()), None)
    if core_py is None:
        fail(f"core {core[:12]} is not installed: run echo-install attach")
    sys.path.insert(0, str(core_py))
    from echo import boot
    sys.exit(boot.main(root, set_path, argv))


if __name__ == "__main__":
    main()
