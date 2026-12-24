"""Tree-internal entry point for the echo repo's `versions:published`:
`python -m echo.publish <worktree> <set> VERSION COMMIT` publishes exactly VERSION tagged at COMMIT, consenting only
to that publication. It is not a core command and is never reachable through `echo release`, which stays behind the
owner's gate."""
import sys
from pathlib import Path

from . import boot, release
from .runtime import Runtime


def main() -> int:
    if len(sys.argv) != 5:
        print("usage: python -m echo.publish <worktree> <set> VERSION COMMIT", file=sys.stderr)
        return 1
    root, set_path, version, commit = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4]

    def run():
        rt = Runtime(root, set_path)
        try:
            return release.publish(rt, version, commit)
        finally:
            rt.close()

    return boot.errors(run)


if __name__ == "__main__":
    sys.exit(main())
