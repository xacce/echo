"""Entry of a set: `python -m echo.boot <worktree> <set.json> <unit> <command> [args]` or a core command.

The client (`_echo/client/echo.py`) puts the set's core on sys.path and calls `main`; `--from <tree>` comes through
`from_tree`, which builds the tree and starts the built core.
"""
import os
import subprocess
import sys
import traceback
from pathlib import Path

from . import trees
from .errors import EchoError, Refused
from .host import python_m

EXIT_REFUSED = 2


def errors(call) -> int:
    """Call mapping the client's expected failures to its messages and exit codes."""
    try:
        return call() or 0
    except Refused as e:
        print(f"echo: {e.point} refused:\n{e}", file=sys.stderr)
        return EXIT_REFUSED
    except EchoError as e:
        print(f"echo: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except SystemExit as e:
        if e.code is None:
            return 0
        if isinstance(e.code, int):
            return e.code
        print(e.code, file=sys.stderr)
        return 1
    except Exception:
        traceback.print_exc()
        return 1


def run(rt, argv: list[str]) -> int:
    """Run `argv` in this process on an existing runtime with the client's error mapping. The runtime stays its
    owner's: never closed here."""
    from . import commands
    return errors(lambda: commands.dispatch(rt, argv))


def main(root: Path, set_path: Path, argv: list[str]) -> int:
    sys.dont_write_bytecode = True
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    from . import commands
    from .runtime import Runtime
    rt = None

    def go():
        nonlocal rt
        rt = Runtime(root, set_path)
        return commands.dispatch(rt, argv)

    try:
        return errors(go)
    finally:
        if rt is not None:
            rt.close()


def from_tree(root: Path, tree: Path, argv: list[str]) -> int:
    """Build `tree`'s units over the project's set, then run `argv` on that dev set with the built core."""
    try:
        set_path, core_py = trees.dev_set(root, tree)
    except EchoError as e:
        print(f"echo: {e}", file=sys.stderr)
        return 1
    env = {**os.environ, "PYTHONPATH": str(core_py), "PYTHONDONTWRITEBYTECODE": "1", "ECHO_BUILD": str(set_path)}
    env.pop("ECHO_FROM", None)
    return subprocess.run([*python_m("echo.boot"), str(root), str(set_path), *argv], env=env).returncode


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit("usage: python -m echo.boot <worktree> <set.json> [args]")
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]))
