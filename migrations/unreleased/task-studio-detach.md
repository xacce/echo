bump: patch
Windows: Studio and a background runner (`run runner start --detach`) no longer die with the terminal or agent session that started them (a job that kills its processes on close, no breakaway: they are created through WMI instead), and a background runner no longer opens a console window for every git, agent or script it starts. Studio's output goes to studio.log next to studio.db.

1. `python _echo/echo.py bundle upgrade`
2. A runner started in the background by the old version: `python _echo/echo.py run runner stop`, then start it again.
