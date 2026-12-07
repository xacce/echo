bump: minor
New bundles `agents` (run claude, codex or opencode agents by model and effort), `agentic-code-analysis` (LLM code analysis by profile, strict JSONL, validated merge; profile `defensive-checks`) and `analysis-gate` (`pr open` refuses while a blocking problem sits on a changed line).
1. Nothing to do unless the user wants them. To use: `python _echo/echo.py bundle install analysis-gate`, then write `_echo/analysis.json` (models, analyses: profile, paths, exclude, notes, block; see `run analysis --help`) and run `python _echo/echo.py trigger install`.
2. Default models when `models` is not set: claude haiku + opencode `opencode-go/deepseek-v4.1-flash`; both CLIs must be on PATH.
