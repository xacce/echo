bump: patch

matt-flow: `run mattflow --help` and `-h` print the usage and exit 0, `run mattflow <command> --help` prints that command's usage (plan, pick, finish-merge, finish-release); a missing plan file is a one-line error, not a traceback. Update the bundle:

    python _echo/echo.py bundle upgrade
