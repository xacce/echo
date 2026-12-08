bump: minor
New bundle `studio`, included by `runner`: one local page per machine (http://echo.localhost:4747) with every runner that ever started on it, alive or not; a project's runs, tasks and events; start, stop, forget. A starting runner installs Studio into the user's folder with autostart (no admin rights) and updates an older one; `run studio open|status|start|install|stop|uninstall`. `ECHO_STUDIO=0` keeps runners away from it.
1. `python _echo/echo.py bundle upgrade`.
