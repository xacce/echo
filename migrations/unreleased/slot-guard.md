bump: patch

Checks judge the worktree they run in, never ECHO_ROOT: the runner gives a slot's agent main's ECHO_ROOT, so a slot
check validated main. They and catalog, compress, analysis and release use the cwd's `gitinfo.worktree()` (a hook:
its repository). ECHO_ROOT stays for shared state: runner, dbs, slots, ARC/matt-flow `root()`; the agents index
still reads it (backlog 96, 206).

A compress/keys/hint task binds to its checkout and, in a slot (a nested project too), to the reservation's `id`,
under a per-slot OS guard the writer takes itself: it holds the slot even if its launcher dies. A freed,
re-reserved, unreadable or old-manager slot blocks with how to requeue; a file job in a free slot is refused; a
result-only `compress add` needs no checkout; a task with no `worktree` or no `reservation` is blocked (requeue it
there). `run slots release --slot N --force` recovers a damaged holder.

Upgrade catalog, compress and slots together: a selective upgrade that leaves an old trigger, runner or slot manager
is refused; drain old releases (no guard) from every branch. `--root DIR` resolves from the caller before dispatch
and names the project for the catalog and its compress/keys follow-ups, even in another repository (ECHO_PROJECT;
stale/old-core: the cwd). `run NAME`, the catalog and the hook start in the project root, so relative paths resolve
there. Update the core first (`python <echo-clone>/echo.py install .`), then the bundles
(`python _echo/echo.py bundle upgrade`).
