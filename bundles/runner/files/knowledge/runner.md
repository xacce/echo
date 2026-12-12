tasks.runner

runner: runs released tasks and spends tokens: start it only when the user says so
start: `python _echo/echo.py run runner start --detach`; stop: `run runner stop`
status: `run runner status`; log: `run runner log [--task ID]`; why a task does not run: `run tasks show ID`
all runners on the machine: `run studio open`
status view for `echo status`: `runner_lib/live.py` (read only): runs in flight (agent+model+minutes), last `waiting` reason per task (current runner, unexpired limit), alive, limits; an old table loses the runs, not the liveness
