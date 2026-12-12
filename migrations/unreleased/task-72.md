bump: patch

Checks judge the worktree they run in, never ECHO_ROOT. The runner starts a slot's agent with main's ECHO_ROOT, so
checks run by hand in a slot validated main. They and the catalog, compress, analysis and release read their
checkout from the cwd (`echo_lib.gitinfo.worktree()`; a hook: its repository). ECHO_ROOT stays for shared state: the
runner's checkout, the task and problems dbs, the slots, Studio, ARC's and matt-flow's `root()`. The agents prompt
index still reads it (a slot shows main's; deferred: backlog 96, 206).

A compress/keys/hint task binds to its checkout and, in a slot, to the reservation's `id`, under a per-slot OS lock
shared with reserve, borrow and release: a release waits for a read or write; a freed, re-reserved or unreadable
slot blocks the task with how to requeue. A file job in a free slot is refused; a result-only `compress add` needs
no checkout. An older task without `worktree` is blocked, never in the runner's checkout; requeue it where the text
is. A holder without an id keeps its old identity: reserve the slot again for a fresh one.

`--root DIR` resolved from the caller names the project for the catalog and its compress/keys follow-ups, even in
another repository (ECHO_PROJECT, scoped to the dispatch; a stale one is ignored; an older core uses the cwd when it
is an echo project). Update echo's core first (`python <echo-clone>/echo.py install .`), then the bundles (`python
_echo/echo.py bundle upgrade`); an older core says so, not a traceback.
