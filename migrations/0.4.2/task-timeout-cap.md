bump: patch
Bundles `agents` 3, `agentic-code-analysis` 3, `analysis-gate` 2: an agent job's timeout is at most 600 s, and 600 s is the default (was 3600 s, and no limit at all for `run agents` without `--timeout`); a bigger timeout is an error and nothing runs. A job that timed out is not run again: the run is not trusted and the gate blocks the PR. `retries` default 2.
1. If these bundles are installed: `python _echo/echo.py bundle upgrade`.
2. If `_echo/analysis.json` has `"timeout"` above 600: lower it to 600 or less, or remove it.
