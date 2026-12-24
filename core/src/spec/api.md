# echo.api

The only module of core a unit imports. Everything a unit gets from core is here; the rest of core is private.

## Context

| name | what |
|---|---|
| `api.unit` | this unit: `name`, `version` (hash), `contract` (api), `path` (its artifact), `resource(path)` |
| `api.units` | the set: `names()`, `get(name)` -> the same shape, `requires(name)` |
| `api.project` | `root` (the worktree the command runs in), `common_dir`, `git_dir`, `is_echo_tree` (False) |
| `api.machine` | `home` (`ECHO_HOME`), nothing writable but `state` stores |
| `api.set` | the running set: `hash`, `path` (what to pass as `ECHO_BUILD` to keep it) |
| `api.settings` | this unit's settings: unit defaults < local `configure` < machine keys |
| `api.of(unit)` | the api of a unit this one requires (directly or not): an exported function of that unit acts as it (`api.of("tasks").store(...)`, `.settings`); any other unit is refused |

## Points

| call | what |
|---|---|
| `api.point("owner:name").values()` | data: contributed values in order, as `(id, value)` |
| `.files()` | data with `dir`: `(id, path)` in order |
| `.call(payload)` | call: `[(id, result)]` |
| `.handlers()` | call: `[(id, run)]`, `run(payload)` calls that contribution alone: the owner runs them its own way (in parallel, with a deadline, each failure on its own); in-process handlers are loaded by `handlers()` in the caller's thread, so runs in threads never import at once |
| `.veto(payload, units=None)` | veto: None, or raises `api.Refused` with every `(id, reason)`; `units`: only their contributions |
| `.provider()` | provide: a callable or None |
| `raise api.Refuse(reason)` | a veto handler refuses |

## Data

| call | what |
|---|---|
| `api.store(name)` | this unit's store: `path`, `lock(shared=False, key=None, wait=None)`, `write(rel, data)`, `append(rel, line)` |
| `api.lock(*stores)` | several in name order |

## Running

| call | what |
|---|---|
| `api.run(unit, command, argv, build=None, root=None, **subprocess)` | another unit's command, in a new process on the same set (`ECHO_BUILD` kept), or on `build`; for this worktree, or `root` |
| `api.command(unit, command, argv, build=None, root=None)` | that command's argv, for a process the unit manages itself (`Popen` with `env(build)`) |
| `api.python()` | the interpreter and env of the set, for processes the unit starts |
| `api.python_launcher()` | the Python command a generated launcher runs: `python` on Windows, `python3` elsewhere |
| `api.env(build=None)` | the environment a child must get to stay on this set, or to run on `build` |
| `api.detach(argv, cwd=None, log=None)` | a process that outlives the caller and its session (Windows: breakaway, else WMI), on `api.env()`; "" or a warning |
| `api.scope(root)` | a runtime of this set scoped to the worktree `root` (another worktree of this clone): installed units reused, its `_echo/local`, settings and handlers isolated; the caller owns it and calls `close()` |
| `api.dispatch(argv, runtime=None)` | a command in this process on `runtime` (default: this runtime) with the client's error mapping; stdout/stderr are the process's, returns the exit code; never closes `runtime` |

`build`: the path of another set (a chain's, recorded when it was released): the child runs that set's core and
units; a set whose file or core is no longer installed is an `EchoError`, never this set instead.

`root`: another worktree of this clone (a borrowed slot): the child runs for it, its project root and working
folder (its `_echo/local`, its git stores); a folder of another clone or none is an `EchoError`.

## Git

`api.git(*args, cwd=None, check=True) -> str`, `api.git_toplevel(path)`, `api.head(path)`.

`api.owner_confirm(lines) -> bool`: the owner's gate, the one for every change only the owner makes (core's
`echo-install`, `echo release`; a unit's, like `problems send`): shows `lines`; at a terminal (stdin and stdout a
person's; on Windows the null device is not one) the owner types `yes` (False otherwise); not at a terminal,
`ECHO_OWNER=1` (an agent sets it only when the owner told it to, for that one command) goes on; anything else raises
`EchoError`. `ECHO_OWNER` never reaches a child: `api.env()` and the core's environment drop it.
`api.gh()`: the gh command line, `["gh"]`, or in tests `[python, $ECHO_GH]` (a script standing in for gh).
The account is the caller's environment (`GH_TOKEN`).

## Release (the echo repo, build.md Release)

`api.release_notes(ref="HEAD") -> [{unit, path, bump, text}]`: the units' `changes/` notes added or changed at `ref`
since the last release tag `ref` holds (every note when there is none); git only. `api.release_check(rev="HEAD",
since=None) -> [unit]`: builds `rev` and the last release, refuses (`EchoError`) a changed unit with no note, a contract
change without a bigger `api`, and no change; else the changed units. With `since` (a branch) it compares `rev` to its
merge base with `since` instead, and no change is fine: a PR's check. The echo repo's local unit feeds them to
`versions:notes`, `versions:new-version` and `pr:before`, and contributes `versions:published`: for the exact version
and commit versions tagged it runs the tree's internal `echo.publish` entry point via
`client.py --from TREE --publish VERSION COMMIT` (the version and commit are arguments, not environment; an `X.Y.Z`
version is validated before dispatch, so no other command such as `check` is selected) with `GH_TOKEN` of pr's
`gh_user` (`echo_ext.pr.gh.env`; a login error keeps its account line and drops raw credential output). Every
`gh release` call names origin's GitHub repository with `--repo`. `echo release` has no publication shortcut and still
passes `api.owner_confirm`; `ECHO_OWNER` stays dropped from every child.

## Import (core:import, points.md)

| call | what |
|---|---|
| `api.echo1_file_hash(path)` | echo 1's hash of a file it installed (the values of `installed["files"]`) |
| `api.echo1_config(v1)` | echo 1's `config.json` as a dict ({} when there is none) |
| `api.echo1_tables(src, db, drop=())` | every row of the echo 1 sqlite `src` into `db` (the unit's own schema, empty tables), by column, ids kept, its WAL included; a table or column `db` lacks is refused unless the table is in `drop`; `{table: rows}`, `-table` for dropped ones that held rows |

## Errors

`api.EchoError(message)`: the unit's expected failure: one line to stderr, exit code 1, no traceback. Anything else
is a bug: traceback mapped to the source.
`api.Busy`: an `EchoError` a lock with a bounded wait raises when its holder keeps it (spec/data.md, Locks).

## Core commands

`context`, `explain <point>`, `new <point|unit> <name>`, `where <unit:id|command>`, `test [unit ...]`, `check`,
`sync`, `release [VERSION] | release check [REV] [--since BASE]` (spec/build.md, Release), `git-hook <hook> [args]` (the dispatcher's entry). A unit may not be named like one.
