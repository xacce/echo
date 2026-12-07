bump: patch
Bundles `agents` 2 and `agentic-code-analysis` 2: opencode gets prompt + message in one attached file (on Windows the .cmd shim cut the multi-line message, agents ran without OWN/OUT); a job whose agent failed, wrote no summary or mostly invalid records runs again (`retries` in `_echo/analysis.json`, default 1); default `timeout` 3600 s.
1. If these bundles are installed: `python _echo/echo.py bundle upgrade`. Nothing else to change.
