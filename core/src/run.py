"""`python -m echo.run <worktree> <unit:id> <owner:point>`: one contribution with `exec: process`, on the set in
ECHO_BUILD. Payload: JSON on stdin; result: JSON on stdout; refusal: exit code 2, the reason on stderr."""
import json
import os
import sys
from pathlib import Path

from .api import Api
from .errors import EchoError, Refuse
from .runtime import Runtime


def main() -> int:
    sys.dont_write_bytecode = True
    root, cid, target = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    rt = Runtime(root, Path(os.environ["ECHO_BUILD"]))
    found = next(((u, c) for i, u, c in rt.effective(target) if i == cid), None)
    if found is None:
        print(f"no contribution {cid} to {target}", file=sys.stderr)
        return 1
    u, c = found
    payload = json.loads(sys.stdin.read() or "null")
    try:
        result = rt.handler(u, c["run"])(Api(rt, u.name), payload)
    except Refuse as e:
        print(str(e), file=sys.stderr)
        return 2
    except EchoError as e:
        print(f"echo: {e}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
