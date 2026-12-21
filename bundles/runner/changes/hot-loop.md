bump: patch
runner loop hot path: Runner.take returns without reading suspended tasks, exclusions or the task list when no place is
free (keeping the first pending note per task), and watch reads a task's status without building its full record.
