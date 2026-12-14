bump: patch
The echo 1 import takes echo 1's skill copies, hooks and links out of every worktree of the clone (its slots too), not only the project's; in another worktree only untracked files are touched (tracked ones follow its commit).
