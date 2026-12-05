bump: minor
New bundles `tests` (tagged tests, runs kept per commit, a PR needs its task's tests passed) and `tests-dotnet`.
1. Nothing to do unless the user wants them. To use: `python _echo/echo.py bundle install tests-dotnet` (or `tests` plus an own adapter in `_echo/scripts/test-adapters/`).
2. Then tag every test (`python _echo/echo.py run tests lint` lists the untagged ones) and run `python _echo/echo.py trigger install`.
