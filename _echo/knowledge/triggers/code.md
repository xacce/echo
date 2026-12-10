triggers

## code
A check is a Python script run from the repo root: exit 0 = OK, its output = the error. git:<hook> triggers run from hook stubs (respect core.hooksPath; exit 0 when the checkout has no _echo/echo.py). echo:pre-pr / echo:post-pr run from bundles/pr/files/scripts/pr.py.
[local] ECHO_ROOT is the root echo was invoked with; it is not the checkout a script judges. The runner starts a
[local] slot's agent with the main checkout's ECHO_ROOT, so a check that read it first judged the main checkout (a
[local] false "installed bundles differ from the source"). A check, and the catalog (validate, migrate, prompt, set),
[local] take the worktree from where they run: echo_lib.gitinfo.worktree(), the git toplevel of the cwd, i.e. the
[local] hook's repo. echo.py and a trigger start a script in the project root, so the cwd is that worktree.
[local] ECHO_ROOT stays for what is shared on purpose: the runner's checkout (scripts/runner.py), the task db
[local] (scripts/tasks.py), the problems db (scripts/problems.py), and mattflow (slots and tasks of the whole
[local] project). Compress, analysis and an agent's prompt index read it for the project echo serves them.
