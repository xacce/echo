bump: minor
New: bundle `compress` (includes `catalog`, `runner`): every `set` of a knowledge text makes a runner task that compresses it with a cheap model (claude haiku by default, `compress` in `_echo/config.json`) and a task after it that writes its search keys. The catalog's `set` fires the new event `echo:knowledge-changed` (args `AREA TAG PATH REF`).
1. `python _echo/echo.py bundle upgrade`.
2. Only when the user wants knowledge compressed by the runner: `python _echo/echo.py bundle install compress`.
