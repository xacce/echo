*

## code
pr start: reserves slot; work only in printed folder; all slots taken -> stop, tell user
slot give back no PR: python _echo/echo.py run slots release
slot project steps (copy cfg, install deps, cleanup): trigger add via python _echo/echo.py trigger add; bind script to echo:slot-created (once/slot) | echo:slot-reserved | echo:slot-released; details: python _echo/echo.py run slots --help
after slot-created script add: run slots prepare
status marks "held by suspended chain" only for slots reserved for TASK `<id>` or `t<id>` (task system id); other names get no mark
