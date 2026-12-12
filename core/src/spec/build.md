# Build, store, client, install

## Unit source

```
<unit>/
  unit.json
  src/            the unit's Python package (echo_ext.<pkg>; core: echo)
  <dir>/          files for data points with that dir (knowledge/, skills/, ...)
  migrate/<store>/<N>.py
  changes/<name>.md   release notes: first line `bump: major|minor|patch`, then text
  tests/
```

Any other top-level entry is a build error. `__pycache__`, `*.pyc` are ignored.

## Artifact

```
<hash>/
  unit.json        as written
  py/echo_ext/<pkg>/...   (core: py/echo/...)
  <dir>/...
  migrate/...
```

`changes/` and `tests/` are not shipped.

- Recipe: every shipped file as (path, mode, sha256 of its bytes), text files with CRLF -> LF and no BOM, sorted by
  path, plus the builder's version. Text = `.py .md .json .txt .toml .yml .yaml .cfg .ini .html .css .js .sh
  .ps1`; others are bytes as they are. The artifact's hash = sha256 of the recipe's canonical JSON.
- Same sources -> same hash on every machine and OS. Paths are checked: no case-insensitive collisions, no Windows
  reserved names, no links, length under 200.
- The builder checks: the unit against `unit.schema.json`; imports (AST) — `echo.api` only from core, other units
  only their `exports.modules` and only from `requires`; every contribution's handler exists; the contract against
  the last release (`api` must grow when it changed).
- A set: units resolved by `requires`, contract versions satisfied, no cycle of contributions, unique ids and
  `dir` names. The set's hash = sha256 of its canonical JSON (`set.schema.json`).

## Store (machine)

```
ECHO_HOME/
  bin/echo-install        shim to the installer of a core artifact
  store/core/<hash>/
  store/bundles/<unit>/<hash>/
  store/sets/<hash>.json
  store/env/<deps hash>/  Python packages of a set's python.deps, by the hash of their sorted list (none when no unit has deps)
  state/                  machine stores
  settings.json           {unit: {machine key: value}}
  trust/allowed_signers   keys release manifests are checked against
```

Only `echo-install` writes `bin/`, `store/`, `trust/`. Artifacts are written to a temp directory, verified against
their hash, then renamed into place, and marked read-only.

## Dev builds (clone)

`<git-common-dir>/echo/build/` holds the same layout as `store/` for artifacts built from working trees. Written
only by the builder (`--from`, `test`), same verify-and-rename, never into `ECHO_HOME`.

## Client

`_echo/client/echo.py`: no echo code; the same file for every version (its own format number `CLIENT = 1`).

1. Project root = the git toplevel of the current directory; `ECHO_HOME` = env or `~/.echo`.
2. The set: `ECHO_BUILD` (a path to a set JSON: a chain keeps its set) if given, else `echo.pin`.
3. Every artifact of the set must be in the store (or, for a `tree:` set, in the clone's dev builds); a missing one:
   exit 3 with one line: `echo: <unit> <hash12> is not installed: run echo-install attach`.
4. `sys.dont_write_bytecode = True`; `sys.path` = the core artifact's `py/`, the set's env; then
   `echo.boot.main(root, set_path, argv)`. Units' packages are found by core's import finder from the set alone.

`echo.pin` has `"client": N`; a client that does not know N refuses with `run echo-install attach`.

## Running sets

Every run of a set records itself in `<git-common-dir>/echo/active/<pid>.json` (worktree, set, start), removed on
exit; stale entries (dead pid) are ignored. `echo-install use` reads them; a chain's set is held by the tasks unit's
own record, not by this.

## --from

`echo.py --from <tree> ...`: snapshot of the tree (tracked + untracked not ignored, as they are on disk now) ->
dev builds of its units -> a `tree:` set: the project's pin with those units replaced -> run. Tracebacks name files
in the tree.

## Tests

`echo test [unit ...]`: builds the tree's units as `--from` does; runs `unittest` discovery over `tests/` of the
named units and of every unit that requires them (all units when core, the spec or the builder changed), each test
with the `echo.testkit` environment: temporary `ECHO_HOME` holding the dev set, a temporary git project with a
client pinned to it. No test sees the real `ECHO_HOME` or the clone's data.

## Install

| command | does |
|---|---|
| `echo-install get <release>` | download the release's manifest and assets, verify signature and sha256, put the artifacts and the set into the store |
| `echo-install init --release R \| --commit SHA [--repo URL] [--units a,b]` | new project: `_echo/client/`, `_echo/local/unit.json` requiring the units (default: all of that echo), then `attach` |
| `echo-install attach` | this clone: install the pin's artifacts (from a release, or built from a published commit), the env, the hook dispatcher, `sync`; changes no tracked file; repeatable |
| `echo-install use <release> \| commit SHA [--repo URL]` | the units `local` requires, from the new echo: install, migrate data on copies (`data.md`), swap data + pin, `check`; any failure puts data and pin back. Refused while another run in the clone is on a set this migrates from |
| `echo-install import` | once: an echo 1 `_echo/` -> client, local, data |
| `echo-install remove` | take echo out of the project (stores kept unless `--data`) |
| `echo-install self <release>` | point `bin/echo-install` at a newer core |

Every command that changes something shows what it will do and waits for `yes` on the terminal; without a
terminal it refuses. The hook dispatcher (one per git hook the core has a point for) runs `<hook>.local` first (a
hook that was there before echo), then `_echo/client/echo.py git-hook <hook>`; without a client it does nothing.
Bootstrap: `get-echo.py` from the release assets creates `ECHO_HOME` and runs `get`.

## Release

`echo release` in the echo repo, on the staging branch, at a commit whose `check` is green: build every unit once
-> `check` of those artifacts on a clean consumer project -> version from `changes/` (the biggest bump) ->
`manifest.json` + `manifest.json.sig` -> tag `v<version>` -> GitHub Release with every asset, through `gh`.
The same contents again: nothing to do. No GitHub Actions.
