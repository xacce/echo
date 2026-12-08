bump: patch

# matt-flow 4: the findings picker has no tools

- agents 7: a job with `"tools": false` gets a plain answer: claude runs with no tools and no permission bypass,
  codex in a read-only sandbox.
- matt-flow 4: the cheap model that picks the findings for the next task runs that way, in an empty folder. In the
  project, with every tool, it read CLAUDE.md, took the task for its own and did it on a branch of its own.
