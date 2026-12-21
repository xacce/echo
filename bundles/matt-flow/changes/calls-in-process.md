bump: patch
echo() runs the commands of units in the flow's set in the flow's own process, scoped to the folder's worktree (the slot's root, git directory and stores), instead of starting the client process per call; a unit or command missing from the set still goes through the client. Output, exit codes and errors are unchanged, and a chain starts far fewer processes.
