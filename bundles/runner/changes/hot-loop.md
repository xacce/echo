bump: patch
runner loop hot path: Runner.take reads exclusions only when a task needs them and returns without reading suspended
tasks, exclusions or the task list when no place is free (keeping the first pending note per task); watch caches an
agent's client output by file stamp, reads a task's status without building its full record and checks a stuck session
at most every 250 ms (or poll_seconds). Task transitions and observable events are unchanged.
