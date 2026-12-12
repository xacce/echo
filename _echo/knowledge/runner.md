tasks.runner

runner: runs released tasks and spends tokens: start it only when the user says so
start: `python _echo/echo.py run runner start --detach`; stop: `run runner stop`
status: `run runner status`; log: `run runner log [--task ID]`; why a task does not run: `run tasks show ID`
all runners on the machine: `run studio open`
status view for `echo status`: `runner_lib/live.py` (read only, optional): runs in flight (agent+model+minutes), current `waiting` reason per task (this runner's event id, that backend's unexpired limit), alive, limits; an old table loses the runs, not the liveness; a stopped runner is never called running
