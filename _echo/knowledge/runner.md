tasks.runner

runner: runs released tasks; agents claude|codex|opencode; several at once; one per project; spends tokens -> start only when user says so
start: `python _echo/echo.py run runner start --detach` (bg); `--once`: stop when nothing left
status: `run runner status` (`--json` programs); shows alive, running, durations, sessions, chats, running finishes
finish: type's `finish` runs in bg (tests, PR); task busy till it ends, deps wait; output `_echo/tasks/runs/<run>.finish.log`; over `finish_minutes` (120) killed; stop waits for it; restart reruns it
threads: max agent sessions + finishes at once (processes, not threads)
log: `run runner log [--task ID]`
agent output: `_echo/tasks/runs/<run>.log`
free place: sessions to continue + `repeat` tasks first (!by priority); then among ready open tasks a priority level is drawn at random by task field `priority` (-10..10, default 0; weight 1.5**N per level, not per task), lowest id of the level goes: higher more often, none starves; set `run tasks field ID priority N`
suspended chain (`run tasks chain ID suspend`): runner starts no task, repeat or reminder of it; session running ends its step + finish, then waits; `status` lists; `resume` -> goes on by itself
stop: `run runner stop`; next start resumes same sessions
restart: a `work` task whose session ended unfinished (reminder lost) gets it again, same 3-in-a-row limit
exclusion key held by another task or chain -> candidate not started, repeated or continued (a step running finishes); a released task with the key depending on the holder takes it over with no gap when the holder is done (not dropped); log `excluded` once per reason; key frees -> highest priority waiting, then lowest id; held state read from the store, survives restart; `status` lists held keys + waiters
nothing runs: tasks still draft -> `run tasks release ID`; runner off -> `status`; deps undone -> `run tasks list --ready`; blocked -> `run tasks show ID` (reason); `suspended` / `waits for suspended chain #N` in `show` -> `run tasks chain N resume`; `for sync #S` -> the sync task S runs first, the chain resumes after it; `waits for KEY held by #N` -> #N runs first (blocked #N holds until moved), `run tasks exclusive`
usage limit: agent stops on its account limit -> run `limited`, not blocked; backend rests till reset from message (else `limit_minutes` 15); tasks -> unlimited fallback or wait, then go on by themselves; `status` shows limits
network error (ECONNRESET, timeout, 5xx at log end): run `interrupted`, event `retry`, same agent resumes; `network_retries` (3) in a row, then fallback/blocked
stuck agent: told continue; stuck again -> task blocked; session ends w/ task in `work` -> reminded; 3x in row -> blocked
cache TTL: task field `ttl` (5m|1h) or prepare's `ttl`, else `runner.ttl` 1h; resumed past TTL -> problem (`run problems list`)
task agent fields: tier, agent, model, effort, fallback, ttl; tier -> agent+model from `_echo/config.json` "tiers" (junior, middle, senior; all 3 needed); no tiers in config -> runner !starts; no tier + no agent&model (or only 1 of them) -> task waits open + problem (`run problems list`), !blocked; problem added once (not again after a restart), closed when the task starts; no default model; other defaults: "runner" (`run runner --help`)
all runners on machine: `run studio open` (http://echo.localhost:4747)
