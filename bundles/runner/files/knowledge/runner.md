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
usage limit: agent stops on its account limit -> run `limited`, not blocked; backend rests till reset from message (else `limit_minutes` 15); tasks -> unlimited fallback or wait, then go on by themselves; `status` shows limits
network error (ECONNRESET, timeout, 5xx at log end): run `interrupted`, event `retry`, same agent resumes; `network_retries` (3) in a row, then fallback/blocked
stuck agent: told continue; stuck again -> task blocked; session ends w/ task in `work` -> reminded; 3x in row -> blocked
cache TTL: task field `ttl` (5m|1h) or prepare's `ttl`, else `runner.ttl` 1h; resumed past TTL -> problem (`run problems list`)
task agent fields: tier, agent, model, effort, fallback, ttl; tier -> agent+model from `_echo/config.json` "tiers" (junior, middle, senior; all 3 needed); no tiers in config -> runner !starts; no tier + no agent&model (or only 1 of them) -> task waits open + problem (`run problems list`, source `runner:model`), !blocked; the problem id is the task field `model_wait` (added once, also across restarts), closed when the task starts; no default model; other defaults: "runner" (`run runner --help`)
all runners on machine: `run studio open` (http://echo.localhost:4747)
