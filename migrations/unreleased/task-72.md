bump: patch

Checks judge the worktree they run in, not ECHO_ROOT. The runner starts a slot's agent with the main checkout's
ECHO_ROOT, so `_echo/checks/echo_source.py`, `core_validation.py`, `catalog_check.py` and the analysis gate, run by
hand in a slot, validated the main checkout (a false "installed bundles differ from the source"). They take the
worktree from their cwd — `echo_lib.gitinfo.worktree()`, the git toplevel of the directory they run in, for a hook
its repository — and never ECHO_ROOT, which stays for what is shared on purpose only: the runner's checkout, the
task db, the problems db, the slots. The catalog, compress, analysis and echo's release script read their worktree
the same way, and a compress task now carries the worktree that made it (`worktree` field), so a `set` in a slot is
compressed there and never writes into the runner's checkout. Update echo's core first (`python
<echo-clone>/echo.py install .`), then the bundles: an older core with these bundle files stops the checks, the
catalog, compress and analysis with a message saying so, not a traceback.

    python _echo/echo.py bundle upgrade

`echo.py run NAME`, the catalog and the agent hook start that script in the project root, so a relative path
argument resolves there and not in the caller's folder; `--root` takes a relative path too.
