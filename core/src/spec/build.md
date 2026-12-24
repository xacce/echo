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
  only their `exports.modules` and only from `requires`; every contribution's handler exists. The contract (hash of
  `exports`, `points`, `commands`, `settings`, `data`) is checked against the last release by `echo release`.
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

1. Project root = the git toplevel of the current directory; outside any worktree (autostart, a git dir or bare repository, when no explicit `GIT_DIR`/`GIT_WORK_TREE`/`GIT_COMMON_DIR` override is set) the project its own file lies in, `<root>/_echo/client/echo.py`, if it is a worktree of its own; a client in no worktree either exits 3, and a missing git says `git not found` (exit 3). Git output is read as UTF-8; explicit repository errors (e.g. dubious ownership, a bad `GIT_DIR` or `.git`) fail closed instead of falling back. Console-free `studio serve` opens Studio's machine log before this step, so bootstrap failures are logged too. `ECHO_HOME` = env or `~/.echo`.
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
named units and of every unit that requires them (all units when core is named or none is). A test's id is
`<unit>/<module.Class.method>`, its group (one process, several at once) `<unit>/<module.Class>`; `<unit>/alone` is the
unit's alone check (below). A run's groups go several at once: the cores shared by the borrowed slots it is split over
(`ECHO_TEST_SLOTS`, 0 or unset: solo) and this folder, at least 1 and at most 16. The same runner speaks the
tests:adapters contract: `test --list [unit ...]` prints
`[{id, file, tags, group}]`, `test --run IDS REPORT` writes `{id: {result, seconds}, "$ordered", "$groups"}`; a project
that develops echo contributes an adapter whose command calls these. Each test runs
with the `echo.testkit` environment: temporary `ECHO_HOME` holding the dev set, a temporary git project with a
client pinned to it (`Project.local(unit)` writes the project's own unit.json, configured again within a test). No test sees the real `ECHO_HOME` or the clone's data.
A stand-in agent is a command of the project's unit (`testkit.stand_in`: a script the local command `stand` runs, the
model `local stand <name>` of the agents backend `script`).
Before its tests every such unit runs alone: `check` of a project holding only it and what it requires must
pass (`testkit.alone`), so a unit that leans on a tag, point or area of a unit it does not require fails there.

## Install

| command | does |
|---|---|
| `echo-install get <release>` | download the release's manifest and assets, verify signature and sha256, put the artifacts and the set into the store |
| `echo-install init --release R \| --commit SHA [--repo URL] [--units a,b] [--light]` | new project: `_echo/client/`, `_echo/local/unit.json` requiring the units (default: all of that echo), then `attach`. `--light`: local gets `configure.core.git_hooks: false`, `configure.core.agent_files: false` and, with agents in the set, `disable: ["agents:agent-files"]` (Light mode below) |
| `echo-install attach` | this clone: install the pin's artifacts (from a release, or built from a published commit), the env, the hook dispatcher, `sync`; changes no tracked file; repeatable |
| `echo-install use <release> \| commit SHA [--repo URL]` | the units `local` requires, from the new echo: install, migrate data on copies (`data.md`), swap data + pin, `check`; any failure puts data, pin and `local` back. Refused while another run in the clone is on a set this migrates from |
| `echo-install import [--release R \| --commit SHA] [--units a,b]` | once, an echo 1 project: its `_echo/` moves to `<git-common-dir>/echo/v1/<time>/`, `init` writes the client and local (a `_echo/local/` the project committed stays: its `requires` say what is installed), then the core command `import` runs `core:import`: each unit takes its own data and settings out of the old `_echo/` (its `configure` goes into local), then echo 1's clone state (`<git-common-dir>/echo-*`) moves to `echo/v1/<time>/git/`; any failure puts the old `_echo/` back; twice is refused. `init`, `import` and `use` stamp every `git` store of the set, so the commit with the pin holds them |
| `echo-install remove` | take echo out of the project (stores kept unless `--data`) |
| `echo-install self <release>` | point `bin/echo-install` at a newer core |

Light mode is what the project's local unit says, so it holds for every clone. `configure.core.git_hooks: false`
(default true): no command of `echo-install` creates, renames or deletes anything in the hooks folder (no dispatcher on
`init`, `attach`, `use`, `import`; `remove` leaves the folder too), and echo's `git-*` points never run. A dispatcher a
clone has from before, or from another worktree (the hooks folder is shared), stays; `git-hook` does nothing in this
project. `disable: ["agents:agent-files"]`: `sync` writes no line in `CLAUDE.md`/`AGENTS.md`, no session hook and no
skills. `configure.core.agent_files: false` (default true) is the choice behind that `disable`: `init`, `import` and
`use` add it when agents is in the new set and take it out when agents is not (an id outside the set is refused); the
plan shows the change. While it is false, `sync` leaves what agents wrote here before (a full echo removed earlier)
as it is and names it. To get agent files back: drop the setting and the `disable`. The installer that runs is the
machine's `bin/echo-install`: one older than light mode installs the hooks (`echo-install self <release>`).

The echo repo runs its own tree's installer, no release needed: `python core/src/client.py --from . echo-install <args>` (e.g. `import --commit SHA` before echo 2's first release).

Every command that changes something shows what it will do and passes the owner's gate (`api.owner_confirm`,
api.md): `yes` typed at a terminal, or `ECHO_OWNER=1` set for it by an agent the owner told to; else it refuses. The hook dispatcher (one per git hook the core has a point for) runs `<hook>.local` first (a
hook that was there before echo), then `_echo/client/echo.py git-hook <hook>`; without a client it does nothing.
Bootstrap: `get-echo.py`, an asset of every release (stdlib only, the release's version, the core asset's sha256 and
the keys of `core/src/allowed_signers.txt` written in): downloads the core asset, checks its sha256, and runs that core's
installer: `trust/allowed_signers` gets the keys, `get` puts the release into the store, `bin/echo-install` is
written. It asks `yes` like every installer command.

## Release

One path, the one every project has: the flow's release task runs `versions make` on the staging branch. In the echo
repo its local unit feeds `versions:notes` from the units' `changes/` notes (`api.release_notes`), refuses in
`versions:new-version` a commit that is not releasable (`api.release_check`) and publishes in `versions:published` the
version versions made: versions computes the version (semver, the biggest `bump:` of the notes), tags it, pushes the
staging branch and the tag, and its local handler runs the tree's internal `echo.publish` entry point
(`client.py --from TREE --publish VERSION COMMIT`) (so a repo pinned to an older core publishes with its tree's
release code); the version and commit are arguments, never environment, and validate to an `X.Y.Z` version before
dispatch. It publishes through pr's `gh_user` account (`echo_ext.pr.gh.env`); a login failure keeps the account error
without raw credential output. Every `gh release` call names the repository derived from origin as `--repo`, so
`GH_REPO` cannot redirect publication. Releasing a release task is the owner's consent to publish what it makes, no
second `yes`. `echo release` has no publication shortcut: it is always behind the owner's gate.

`python _echo/client/echo.py release [VERSION]` (default: the last release tag `HEAD` holds) publishes or finishes a
tag by hand, behind the owner's gate (`api.owner_confirm`); it still refuses without a terminal or `ECHO_OWNER=1`.
Every unit of the tag's commit (`git archive`: nothing of the worktree) is built once; its zip assets carry fixed
Unix metadata and POSIX path order so the bytes are the same on every platform. The tag on origin is resolved to its
commit (annotated tags peeled) and refused when it is at another commit than the local tag; a failed GitHub Release
view is an error unless its trimmed diagnostic is exactly gh's `release not found`.

1. The last release before it: the highest tag `vX.Y.Z` below it in its history. An echo 1 tag (no
   `core/unit.json` in it) counts for the version only: the release is a first one.
2. Changes since it: units whose artifact hash differs, units added or removed; none is refused. Every changed unit
   has a note in its `changes/` added since the last release; a changed contract needs a bigger `api`, and `api`
   never goes down. A first release needs no note per unit. `release check [REV] [--since BASE]` runs only this.
3. `check` of the artifacts on a clean project (`echo.testkit`, a temporary `ECHO_HOME`).
4. Assets: `<unit>-<hash12>.zip` each, `manifest.json` + `manifest.json.sig` (core's machine setting `release_key`,
   the private key; the signature must verify against `core/src/allowed_signers.txt` of the commit), `get-echo.py`. The
   Release's text: the notes since the last release, by unit.
5. Push the tag to origin when it is not there, `gh release create` with every asset (`gh` acts as the caller's
   environment: `GH_TOKEN`; the repo's `versions:published` handler sets it from pr's `gh_user`). No GitHub Actions.

The push and the GitHub Release are each made only when missing: after a failure, `versions publish VERSION COMMIT`
or `echo release VERSION` again finishes it. Repairs of one tag are serialized. Before publishing, retained assets are
verified (by digest, or by downloading them when no digest is given) together with the replacement files against the
signed manifest; a mismatch stops the publication. Only missing assets are sent without `--clobber`; confirmed failed
placeholders are replaced separately, selectively, with `--clobber`, leaving completed assets untouched. A complete
draft is published (`gh release edit --draft=false`) before success is reported; a Release with every complete asset
and not a draft: nothing to do. The consent of `versions:published` is for exactly that publication and travels only
in the tree-internal `--publish VERSION COMMIT` arguments, never in the environment or through `echo release`;
`echo release`, `echo-install` and `problems send` keep their owner's gate. The notes in `changes/` stay: they are
the units' history.
