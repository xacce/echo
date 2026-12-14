tasks.runner

runner: runs released tasks and spends tokens: start it only when the user says so
start: `python _echo/client/echo.py runner start --detach` (in the clone's main checkout); stop: `runner stop`
status: `runner status`; log: `runner log [--task ID]`; spend: `runner spend [ID]`; why a task does not run: `tasks show ID`
a task type's steps: its unit's `tasks:types` command, `<unit> <command> prepare|finish`, JSON on stdin, on the chain's set; a finish must bear a second run
services (`runner:services`): a unit's long process the runner starts, restarts a minute after it ended and stops with itself; `stop: stdin` opts into a pipe closed on stop (`ECHO_STOP_ON_STDIN=1`)
all runners on the machine: `studio open`
