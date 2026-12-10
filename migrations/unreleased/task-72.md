bump: patch

Checks judge the worktree they run in, not ECHO_ROOT. The runner starts a slot's agent with the main checkout's
ECHO_ROOT, so `_echo/checks/echo_source.py`, `core_validation.py`, `catalog_check.py` and the analysis gate, run by
hand in a slot, validated the main checkout (a false "installed bundles differ from the source"). They take the
worktree from their cwd, the git toplevel of the directory they run in (for a hook, its repository);
`echo_lib.gitinfo.worktree()`. ECHO_ROOT is kept for what is shared on purpose only: the runner's checkout, the task
db, the problems db, the slots. The catalog script takes its knowledge from the worktree too, and `echo.py run`
starts a script in the project root. Update the bundles:

    python _echo/echo.py bundle upgrade
