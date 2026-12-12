bump: patch

Checks judge the worktree they run in, never ECHO_ROOT: a slot's agent gets main's ECHO_ROOT, so a slot check
validated main. Checks, catalog, compress, analysis and release use the cwd's `gitinfo.worktree()` (a hook: its
repository). ECHO_ROOT stays for shared state: runner, dbs, slots, ARC/matt-flow `root()`.

A compress/keys/hint task binds to its checkout and, in a slot (a nested project too), to the reservation's `id`,
under a per-slot OS guard the writer takes itself: it holds the slot even if its launcher dies. A freed, re-reserved
or unreadable slot blocks with how to requeue; a file job in a free slot is refused; a task with no `worktree` or
`reservation` is blocked. `run slots release --slot N --force` recovers a damaged holder.

Upgrade catalog 15, compress 13 and slots 19 together (`requires`): a selective upgrade that leaves an old trigger,
runner or slot manager is refused; drain old releases (no guard) from every branch. Dev's slots 18 is another release
(no reservation `id`, no guard): compress 13 needs slots 19, whose `id` binds a queued write. `--root DIR` resolves
from the caller and names the catalog's project and its compress/keys follow-ups even in another repository
(ECHO_PROJECT; stale/old-core: the cwd). `run NAME`, the catalog and the hook start in the project root, so relative
paths resolve there. Update the core first (`python <echo-clone>/echo.py install .`), then the bundles
(`python _echo/echo.py bundle upgrade`).
