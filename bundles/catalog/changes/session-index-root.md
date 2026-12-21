bump: patch
The knowledge index in an agent's task prompt comes from the worktree the agent runs in (its slot), not the main checkout: areas and tags a branch adds or removes there show up in that session, while the main checkout keeps its own. A task started in a subdirectory of a worktree uses that worktree's index too; one running in another repository uses the calling project's context.
