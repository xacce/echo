bump: minor
New: slot scripts. Projects bind their own steps to `echo:slot-created` (once per slot), `echo:slot-reserved`, `echo:slot-released`; `run slots prepare` reruns slot-created on free slots. Slots 4.
1. `python _echo/echo.py bundle upgrade`. Conflicts: show them to the user.
2. If the project prepares slots by hand (copies configs, installs dependencies), offer the user to move that into a script bound with `python _echo/echo.py trigger add echo:slot-created scripts/<x>.py`, then `python _echo/echo.py run slots prepare`.
