bump: patch
Bundles `file-limits` 2, `dotnet-limits` 2, `unity-limits` 2, `rust-limits` 2, `agentic-code-analysis` 4, `analysis-gate` 3, `tests` 2: check messages no longer order a mechanical fix. A size limit prints the facts (`path: N lines, limit L`) and one guidance block: find the responsibilities and split along them, or stop and tell the user. The analysis gate prints, under the blocking lines, the profile's `guidance` for each kind found (new optional field in a profile's `.json`). `tests check` asks to find whether the code or the test is wrong.
1. If these bundles are installed: `python _echo/echo.py bundle upgrade`.
2. A project profile in `_echo/analysis/profiles/` may add `"guidance": {"_": "...", "<KIND>": "..."}` to its `.json`.
