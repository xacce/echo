# Data

A unit keeps data only in the stores it declares (`unit.json: data`). It reaches one with `api.store(name)`.

## Where

| scope | path | for |
|---|---|---|
| `git` | `<worktree>/_echo/data/<unit>/<store>/` | data that travels with the code (in git) |
| `clone` | `<git-common-dir>/echo/data/<unit>/<store>/` | data shared by every worktree of the clone, not in git |
| `machine` | `ECHO_HOME/state/<unit>/<store>/` | data of the machine (Studio, registries) |

A store's directory is created on first use, stamped with the unit's format. `kind: cache|scratch` stores are
never migrated nor backed up: a format change empties them.

## Format

- `<store>/.format`: `{"format": N}`. The unit declares the format it reads and writes.
- Store older than the unit: the unit refuses: "store <unit>:<store> is format N, this echo needs M: run
  `echo-install use`" — only `echo-install use` migrates.
- Store newer than the unit: refuses: "store <unit>:<store> is format N, newer than this echo (M)".
- `migrate/<store>/<N>.py` defines `up(store: Path) -> None` (stdlib only), taking the store from N to N+1, in place, on the
  copy `use` hands it.

## Locks

- `with api.store(name).lock():` an exclusive lock of the store (an OS file lock, released with the process; a
  `git` store's lock file is `<git-dir>/echo/locks/<unit>/<store>.lock`, others' `<store>/.lock`). `.lock(shared=True)` for readers that need a consistent view.
- `.lock(key=K)`: a lock of one thing in the store (a record, a slot; `K` is `[A-Za-z0-9._-]+`), independent of the
  store's lock and of other keys; its file lies in `<store>/.locks/` (`git` store: `<git-dir>/echo/locks/<unit>/<store>.locks/`).
- `.lock(wait=W)`: None waits for the holder, 0 tries once, a number waits that long; then `api.Busy` (an
  `EchoError`: the caller's retryable condition, one line when nobody catches it).
- Several stores at once: lock them in name order (`api.lock(*stores)` does).
- Writes: `store.write(path, data)` writes atomically (temp file + replace; a reader holding the file open,
  which makes Windows refuse the replace, is waited for up to half a second); `store.append(path, line)` appends one
  line atomically. Reads need no lock unless they need a view across files.
- `echo-install use` takes every lock of the clone exclusively for the migration.

## `echo-install use` and data

1. Copy every `git` and `clone` store of `kind: data` whose format changes into `<git-common-dir>/echo/use/<id>/`.
2. Migrate the copies; run `echo check` of the project on the new set against them.
3. Take every store lock; write the journal `<git-common-dir>/echo/use/<id>/journal.json`; replace the stores and
   the pin; mark the journal done. An interrupted `use` is finished or undone from the journal by the next
   `echo-install` run (the installer, not the set being installed, reads it).
4. The previous stores stay in `use/<id>/before/` until the next successful `use`: `echo-install use <old>` puts
   them back.
5. While another worktree of the clone runs a set that reads an older format of a changed clone store, `use`
   refuses and names the worktree.
