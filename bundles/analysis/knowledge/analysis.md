analysis

analysis: agents read code per profile (`python _echo/client/echo.py analysis profiles`) and report problems; settings: `configure.analysis` in `_echo/local/unit.json`
run: `python _echo/client/echo.py analysis run [--only NAME] [--changed-from BASE]`; spends tokens: ask the user first
a new profile (`_echo/local/analysis-profiles/<name>.md` + `.json`) or settings: only with the user's consent
