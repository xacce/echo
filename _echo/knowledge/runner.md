tasks.runner

runner: runs released tasks; agents claude|codex|opencode; several at once; one per project; spends tokens -> start only when user says so
start: `python _echo/echo.py run runner start --detach` (bg); `--once`: stop when nothing left
status: `run runner status` (`--json` programs); shows alive, running, durations, sessions, chats
log: `run runner log [--task ID]`
agent output: `_echo/tasks/runs/<run>.log`
stop: `run runner stop`; next start resumes same sessions
nothing runs: tasks still draft -> `run tasks release ID`; runner off -> `status`; deps undone -> `run tasks list --ready`; blocked -> `run tasks show ID` (reason)
stuck agent: told continue; stuck again -> task blocked; session ends w/ task in `work` -> reminded; 3x in row -> blocked
task agent fields: agent, model, effort, fallback; defaults: `_echo/config.json` "runner" (`run runner --help`)
all runners on machine: `run studio open` (http://echo.localhost:4747)
