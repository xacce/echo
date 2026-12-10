*

A check is a script run from the repo root: exit 0 = OK, anything else is the error it prints. It judges the worktree
it runs in (`echo_lib.gitinfo.worktree()`, the git toplevel of the cwd, for a git hook its repository), never
ECHO_ROOT: the runner starts a slot's agent with the main checkout's ECHO_ROOT.
