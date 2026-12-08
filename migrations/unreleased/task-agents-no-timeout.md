bump: minor
Agents have no timeout by default and no upper limit. Run `python _echo/echo.py bundle upgrade`. If `_echo/analysis.json` sets `timeout` only because of the old 600 s limit, remove it.
