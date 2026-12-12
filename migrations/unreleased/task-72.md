bump: patch

Checks judge the worktree they run in, never ECHO_ROOT. The runner starts a slot's agent with the main checkout's
ECHO_ROOT, so the pre-commit checks and the analysis gate, run by hand in a slot, validated main. They take the
worktree from their cwd (`echo_lib.gitinfo.worktree()`: the git toplevel, a hook its repository). Catalog, compress,
analysis and release do the same. ECHO_ROOT stays for what every worktree shares: the runner's checkout, the task
and problems dbs, the slots.

A compress or keys task that writes files records its checkout (`worktree`) and, in a slot, that slot's reservation
(`reservation`: slots.py's holder). If the slot was released and reserved for another task before it runs, it
blocks with the reason and how to requeue, instead of reading the new text or writing it into its knowledge. A
file-writing task from an older compress has no `worktree`: it is blocked too, never run in the runner's checkout;
requeue it where the text is (`set`, `run compress add`).

`--root DIR` names the project for the catalog's changes even inside another repository (ECHO_PROJECT); the checks
still judge the git toplevel. `run NAME`, the catalog and the hook start in the project root, so relative paths and
`--root` resolve there.

Update echo's core first (`python <echo-clone>/echo.py install .`), then the bundles: an older core with these files
stops the checks, catalog, compress and analysis with a message, not a traceback.

    python _echo/echo.py bundle upgrade
