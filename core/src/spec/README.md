# echo 2 contracts

The rules every part of echo is built on. Schemas: `unit.schema.json`, `pin.schema.json`, `manifest.schema.json`,
`set.schema.json`. The API units get: `api.md`. Points: `points.md`. Data: `data.md`. Build, store, install: `build.md`.

## Terms

| Term | Meaning |
|---|---|
| unit | one buildable part of echo: `core`, a bundle, a third-party bundle, a project's `local`. One template for all |
| core | the minimal runtime: build, store, pin, points, data, `echo.api`. Knows no bundle |
| bundle | a unit with one function of echo (tasks, runner, catalog, ...) |
| local | the project's own unit, `_echo/local/`: enabled bundles, their settings, the project's scripts, knowledge, overrides |
| artifact | a built unit: immutable directory keyed by its recipe hash |
| set | a resolved, compatible set of artifacts: core + units; keyed by its hash |
| store | `ECHO_HOME/store/`: artifacts and sets installed on the machine; only `echo-install` writes it |
| dev build | an artifact or set built from a working tree, in `<git-common-dir>/echo/build/` |
| pin | `_echo/client/echo.pin`: the set a project runs on |
| client | `_echo/client/`: `echo.py` (entry) + `echo.pin`. Changed only by `echo-install` |
| point | a named extension slot a unit offers: `<owner>:<point>` |
| contribution | what a unit gives to another unit's point; id `<unit>:<id>` |
| store (data) | a named data location a unit owns: `<unit>:<store>`, scope git, clone or machine |
| release | a GitHub Release of the echo repo: every artifact + `manifest.json`, built locally by `versions make` (or `echo release`) |

## Places

| Place | Path | Holds | Written by |
|---|---|---|---|
| sources | echo repo: `core/`, `bundles/<b>/`, `integration/` | units, cross-unit scenarios | tasks -> PR |
| machine | `ECHO_HOME` (default `~/.echo`) | `bin/echo-install`, `store/`, `state/`, `settings.json` | `bin`, `store`: `echo-install`; `state/`: units through the API; `settings.json`: a person |
| clone | `<git-common-dir>/echo/` | `data/` (clone stores), `build/` (dev builds), `hooks` dispatcher state | units through the API; builder |
| project | `_echo/client/`, `_echo/local/`, `_echo/data/` | client, local unit, git stores | `echo-install`; the project; units through the API |

`ECHO_HOME` is never written in the project. Nothing outside these places belongs to echo, except the agent files
`sync` generates (registered; git-excluded unless git tracks the file a fragment is in): agents' one fixed line in
`CLAUDE.md`/`AGENTS.md`, its session hook, the agent skills.

## Names

- Unit name: `[a-z][a-z0-9-]{0,39}`. Python package: `echo_ext.<name with - as _>`; two names that map to the same
  package are a build error. `core`'s package is `echo`; its public module is `echo.api`.
- Reserved unit names: `core`, `local`, `echo`, and every core command name (`api.md`).
- Every addressable thing is `<unit>:<name>`: points, contributions, stores, commands, settings keys.

## One way

| Need | The only way |
|---|---|
| find echo | `_echo/client/echo.py` reads `echo.pin` |
| run echo | `python _echo/client/echo.py <unit> <command> [args]`; core commands without a unit |
| extend a unit | a contribution to one of its points |
| change another unit's behaviour | `local` disables or overrides a contribution or a file (only `local` may) |
| configure a unit | its declared settings, set by `local` (`configure`), personal keys by the machine |
| keep data | a declared store, reached through `api.store` |
| change data format | a migration in `migrate/<store>/`, run by `echo-install use` |
| change echo's version | `echo-install use <release | commit>` |
| run your own tree | `--from <tree>` (a dev build) |
| test | `echo test [unit]`, temporary `ECHO_HOME` and project |
| verify everything | `echo check`, the same run in the PR check |
| release echo | in the echo repo: `versions make` on staging (the version from the `changes/` notes, the tag, its GitHub Release through the local `versions:published` handler); `echo release [VERSION]` by hand finishes or republishes one behind the owner's gate |
