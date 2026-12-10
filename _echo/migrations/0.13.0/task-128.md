bump: minor

Bundle `tests` 5, `tests-python` 2: a test's speed limit scales with the machine's CPU and disk load while it ran
(psutil); runs.jsonl keeps the load and the multiplier.
1. `python _echo/echo.py bundle upgrade` (installs psutil with pip into the user site; if pip fails, see
   `python _echo/echo.py run problems list` and install it by hand: `python -m pip install --user psutil`;
   a Debian/Ubuntu/Homebrew Python refuses that as an externally-managed environment: add
   `--break-system-packages`, or run echo with a venv's Python, `python -m venv .venv` and its pip).
2. A custom test adapter may report `"load"` per test (see `python _echo/echo.py run tests --help`); without it the
   adapter's tests keep their bare limits and `run` says so. Nothing to do otherwise.
