bump: minor

tests: a project's own test adapters live outside `_echo/` now, in `echo-tests/adapters/NAME.py` (`tests.adapters` in `_echo/config.json` sets another folder). Echo reads both folders; install and upgrade never touch the project's one, while a file written by hand into `_echo/scripts/test-adapters/` is replaced by the next bundle upgrade. The same adapter name in both folders is an error naming both files. `python _echo/echo.py run tests adapter check NAME` runs the adapter's `list` and one `run` and says what breaks the contract (JSON, an id and a file per test, the ids unique, a result and seconds in the report).

Update the bundle:

    python _echo/echo.py bundle upgrade

A project that added its own adapter to `_echo/scripts/test-adapters/` moves it to `echo-tests/adapters/`; the ids do not change.
