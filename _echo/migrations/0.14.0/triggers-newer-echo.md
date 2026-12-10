bump: patch

A trigger in `_echo/triggers.txt` that this echo does not know (`git:` or `echo:`, e.g. one a newer echo added on another branch) no longer breaks reading the file: it is kept and never fired. A worktree on a newer branch (a slot) no longer fails `slots reserve` or a runner's `prepare` with "unknown trigger". Adding a binding still refuses an unknown trigger.
