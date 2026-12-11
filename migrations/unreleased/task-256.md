bump: minor

tests: a project's own test adapters live outside `_echo/` now, in `echo-adapters/NAME.py` (`tests.adapters` in `_echo/config.json` sets another folder; a folder inside `_echo/` is refused - that one is a bundle's). Echo reads both folders; install and upgrade never touch the project's one. A `_`-prefixed file or `__init__.py` is a helper, not an adapter. `_echo/scripts/test-adapters/` is echo's: a file no installed bundle delivered is refused by name (without `_echo/bundles.json` echo cannot tell and accepts it), and a name in both folders is an error naming both - a name belongs to echo, and another name changes the ids (`NAME:ID`), so the journal and the proof start over. An adapter with no test yet is fine. `python _echo/echo.py run tests adapter check NAME` runs the adapter's `list` and one `run` (bounded: 15s and the very-slow limit plus a minute, the process tree killed at the bound) and says what breaks the contract (JSON, an id and a repo-relative file per test, the ids unique, a result and seconds in the report).

Update the bundle:

    python _echo/echo.py bundle upgrade

An adapter of your own written into `_echo/scripts/test-adapters/` is not replaced by the upgrade: move it and delete the old copy, nothing removes it for you (while it lies there, echo refuses every tests command, the pre-commit lint too, until it is gone):

    mkdir -p echo-adapters
    git mv _echo/scripts/test-adapters/NAME.py echo-adapters/NAME.py   # `mv` if it was never committed
