# Points

A point is the only way one unit extends another. The owner declares it in `points`; others contribute in `contrib`
(`"<owner>:<point>": [...]`). A unit contributes only to points of units it `requires` (or its own).

## Modes

| mode | contributions | the owner gets | handler |
|---|---|---|---|
| `data` | `value` (JSON, valid against `schema`), or files when the point has `dir` | `api.point(p).values()` / `.files()`: every contribution in order | — |
| `call` | `run` | `api.point(p).call(payload)`: each handler in order; list of results | `(api, payload) -> result` |
| `veto` | `run` | `api.point(p).veto(payload)`: handlers in order; the first refusal stops (`collect`: every one runs, all refusals) | `(api, payload) -> None`, refuses with `raise api.Refuse(reason)` |
| `provide` | `run` | `api.point(p).provider()`: the one handler, or None (`optional: false`: the set must have exactly one) | `(api, payload) -> result` |

- Payload and result are JSON values, checked against `schema` and `result` when the point gives them.
- `exec: process`: the handler runs as `python -m echo.run <set> <unit>:<id>` of the same set, payload on stdin,
  result on stdout as JSON, refusal as exit code 2 with the reason on stderr; any other non-zero exit is a failure.
- A handler that raises anything but `api.Refuse` is a failure of its unit: the point call fails with the
  contribution's id and the traceback mapped to its source.

## Order

1. Units in dependency order (`requires`, a topological sort; equal ones by name). `local` is always last.
2. Within that, `after` / `before` (ids `<unit>:<id>`), across units too.
3. Equal ones by id. A cycle is a build error of the set.

## Files of a data point (`dir`)

A data point with `dir: "knowledge"` takes every file under `<unit>/knowledge/` of every unit in the set as a
contribution. Its id: `<unit>:knowledge/<relative path>`. A `dir` name is unique in the set and is not one of
`src`, `migrate`, `changes`, `tests`. Any other top-level directory of a unit is a build error.

## Disable and override (local only)

- `disable: ["<unit>:<id>"]` leaves a contribution out; a file contribution by its id (`tasks:knowledge/tasks.md`).
- `override: {"<unit>:<id>": {"run": "...", "base": "<sha256>"}}` replaces a handler; `{"file": "...", "base": ...}`
  replaces a file contribution by local's own file. `base` is the sha256 of the original; when the original
  changes, `check` refuses: "override of <id> is stale: the original changed, see `echo where <id>`".
- An id that does not exist is an error of `check`.

## Core's points

| point | mode | payload | when |
|---|---|---|---|
| `core:check` | veto, collect | `{}` | `echo check [unit ...]` (only the named units' checks); the PR check runs the same |
| `core:sync` | call | `{"worktree": path}` -> `{"files": [...], "fragments": [...]}` | `echo sync`, `echo-install attach` |
| `core:import` | call | `{"v1", "common", "installed"}` -> `{"configure"?, "contrib"?, "disable"?, "took"?, "notes"?}` | once, `echo-install import`: each unit takes its own data and settings out of an echo 1 `_echo/` (Import below) |
| `core:git-<hook>` | `pre-*`, `commit-msg`, `prepare-commit-msg`, `push-to-checkout`: veto collect; others: call | `{"args": [...], "stdin": text}` | the clone's git hook dispatcher; nothing runs while core's setting `git_hooks` is false |

`core:sync` results: `files` — `{"path": worktree-relative, "text": ...}`, whole files echo owns; `fragments` —
`{"path": ..., "marker": id, "text": ...}` (a block between `<!-- echo:<id> -->` lines in a text file) or
`{"path": ..., "json": [key path], "value": ...}` (one key of a JSON file). `sync` writes them, keeps the registry
(`<git-dir>/echo/sync.json`: what it wrote, with hashes and the contribution it is from), puts whole files and the files of fragments git does not
track into `info/exclude`, removes what a contribution no longer gives, and refuses when a file or fragment it wrote
was changed by someone else, or when a file or JSON key it would take holds something that is not echo's. With core's
setting `agent_files` false, what `agents:agent-files` wrote before is neither checked nor removed (build.md, Light mode).

## Import

`echo-install import` runs core:import once per clone. Payload: `v1` (the old `_echo/`, kept out of the worktree),
`common` (the clone's git common dir), `installed` (what echo 1's bundles put there, from its `bundles.json`; the
rest is the project's own: only that is carried). A unit writes its stores itself and returns `configure`
(`{unit: settings}`: its own or a required unit's), `contrib` (local's contributions, e.g. the project's
`catalog:bindings`), `disable` (`<unit>:<id>` local leaves out, e.g. an area the project
removed in echo 1), `took` (old paths, `config.json:<key>` and `triggers.txt:<line>` it carried or settled) and `notes`. Core checks the
settings and contributions, writes local's unit.json, and prints `not carried:` for every file, trigger line and
config key of the old `_echo/` nobody took (echo 1's machinery and unchanged bundle files aside). A failure leaves
nothing: the clone's and machine's stores the import made are removed, `echo-install` puts echo 1 back. An old
shape a unit does not know is a failure (`api.EchoError`), never a guess.

## Ids

Every namespace a unit fills — commands, points, contributions, stores, settings keys, files of `dir` points — is
`<unit>:<name>`; a unit owning a namespace of its own (task types, services, adapters, tests) declares it as a
`data` point and so gets the same uniqueness check of the set.
