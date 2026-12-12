"""The script agent of matt-flow's tasks without a model (tests, post-merge-tests, land, tests-refresh) and of a
merge-dev, release or sync finish tried again: the runner's script backend runs this file in the task's folder, the
prompt on stdin, on the chain's set (ECHO_BUILD). It runs `matt-flow session` by the folder's client, which keeps
ECHO_BUILD. A line every minute keeps the runner from taking a long test run for a stuck session."""
import subprocess
import sys
import threading
import time
from pathlib import Path


def beat(stop: threading.Event) -> None:
    began = time.time()
    while not stop.wait(60):
        print(f"tests running, {(time.time() - began) / 60:.0f} min", flush=True)


def main() -> int:
    sys.stdin.read()  # the prompt: nothing to read in it
    root = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True,
                          encoding="utf-8").stdout.strip()
    stop = threading.Event()
    threading.Thread(target=beat, args=(stop,), daemon=True).start()
    try:
        return subprocess.run([sys.executable, str(Path(root) / "_echo" / "client" / "echo.py"), "matt-flow",
                               "session"], cwd=root).returncode
    finally:
        stop.set()


if __name__ == "__main__":
    sys.exit(main())
