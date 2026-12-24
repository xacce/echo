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


def git_flags() -> dict:
    """Windows: git under pythonw (autostart) gets no console window of its own."""
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def toplevel() -> Path:
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, **git_flags())
    if r.returncode == 0:
        return Path(r.stdout.strip())
    # Started outside any worktree: the installed client (<root>/_echo/client/echo.py) belongs to the project it
    # lies in, if that project is a worktree of its own.
    here = Path(__file__).resolve()
    if here.name == "echo.py" and here.parent.name == "client" and here.parent.parent.name == "_echo":
        root = here.parent.parent.parent
        r = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                           **git_flags())
        if r.returncode == 0 and Path(r.stdout.strip()).resolve() == root:
            return root
    fail("not in a git worktree")


def common_dir(root: Path) -> Path:
    r = subprocess.run(["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                       capture_output=True, text=True, **git_flags())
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
    root = toplevel()
    home = Path(os.environ.get("ECHO_HOME") or Path.home() / ".echo")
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
