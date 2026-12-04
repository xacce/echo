*

## code
`pr start` reserves a slot: work only in the folder it prints. All slots taken: stop, tell the user. Give a slot back without a PR: `python _echo/echo.py run slots release`.
Project steps for slots (copy local configs, install dependencies, cleanup): bind a script to `echo:slot-created` (once per slot), `echo:slot-reserved` or `echo:slot-released` with `python _echo/echo.py trigger add`; details in `python _echo/echo.py run slots --help`. After adding a slot-created script: `run slots prepare`.
