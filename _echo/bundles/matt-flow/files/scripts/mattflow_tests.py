"""The agent of matt-flow's `tests`, `tests-slow`, `post-merge-tests` and `land` tasks, and of a merge-dev or release
finish tried again (backend script, no model): runs the task in ECHO_TASK_SCOPE through mattflow.py. A line every minute keeps the runner from taking a long test run for a stuck
session."""
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mattflow  # noqa: E402


def beat(stop: threading.Event) -> None:
    began = time.time()
    while not stop.wait(60):
        print(f"tests running, {(time.time() - began) / 60:.0f} min", flush=True)


if __name__ == "__main__":
    sys.stdin.read()  # the prompt: nothing to read in it
    stop = threading.Event()
    threading.Thread(target=beat, args=(stop,), daemon=True).start()
    try:
        sys.exit(mattflow.run_as_agent())
    finally:
        stop.set()
