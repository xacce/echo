bump: patch
When a reused slot switches back to a branch that tracks an older echo-generated file (its `.codex/hooks.json`),
`sync` reconciles the worktree's sync registry with the file Git restored from the index, so that checkout's sync
runs instead of refusing it as changed since echo wrote it. A locally edited tracked file still refuses. Same-blob
rewrites of a single modified tracked file are settled too, leaving the slot clean.
