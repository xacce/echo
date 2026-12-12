"""The script agent of a tests-repair task: the runner's script backend runs this file in the task's folder, the
prompt on stdin, on the set the task runs on (ECHO_BUILD). It runs `tests-repair session` by the folder's client,
which keeps ECHO_BUILD."""
import subprocess
import sys
from pathlib import Path


def main() -> int:
    sys.stdin.read()  # the prompt: nothing to read in it
    root = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True,
                          encoding="utf-8").stdout.strip()
    return subprocess.run([sys.executable, str(Path(root) / "_echo" / "client" / "echo.py"), "tests-repair",
                           "session"], cwd=root).returncode


if __name__ == "__main__":
    sys.exit(main())
