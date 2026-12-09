tasks.runner

runner: runs released tasks; agents claude|codex|opencode; several at once; one per project; spends tokens -> start only when user says so
start: `python _echo/echo.py run runner start --detach` (bg); `--once`: stop when nothing left
status: `run runner status` (`--json` programs); shows alive, running, durations, sessions, chats, running finishes
finish: type's `finish` runs in bg (tests, PR); task busy till it ends, deps wait; output `_echo/tasks/runs/<run>.finish.log`; over `finish_minutes` (120) killed; stop waits for it; restart reruns it
threads: max agent sessions + finishes at once (processes, not threads)
log: `run runner log [--task ID]`
agent output: `_echo/tasks/runs/<run>.log`
stop: `run runner stop`; next start resumes same sessions
nothing runs: tasks still draft -> `run tasks release ID`; runner off -> `status`; deps undone -> `run tasks list --ready`; blocked -> `run tasks show ID` (reason)
stuck agent: told continue; stuck again -> task blocked; session ends w/ task in `work` -> reminded; 3x in row -> blocked
task agent fields: agent, model, effort, fallback; defaults: `_echo/config.json` "runner" (`run runner --help`)
all runners on machine: `run studio open` (http://echo.localhost:4747)
