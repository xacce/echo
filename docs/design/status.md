# `echo status`: one picture of the pipeline

Status: built (#99). Code: `echo_lib/status.py`.

`python _echo/echo.py status` prints where every piece of work stands on the way chain -> dev -> staging ->
version, and what holds it. `--json` gives the same data; `-v` lists every commit, migration and link.

Core owns the picture: it defines the stages and fills what it knows from git. Bundles only report into it.

## Stages

In order; the branch names come from `branches` in `_echo/config.json` (both default to the repo's main branch).

| stage   | core fills                                                              | the next step     |
|---------|-------------------------------------------------------------------------|-------------------|
| chains  | nothing: work in flight is the bundles' (tasks, matt-flow)              | into dev          |
| dev     | its head, the commits dev has since the last version (in dev, not released), how many staging lacks | into staging |
| staging | its head, the commits staging has since the last version                | the next version  |
| version | the last version (tag `v<version>` on staging, the project's scheme), migrations/unreleased/ on dev and the next version they make | published |

A branch is read at origin's ref when the clone has one (`origin/dev`, as of the last fetch; status never
fetches), else at the local branch. Merge commits are not listed: the commits they bring are. When dev and
staging are one branch, the dev stage says so, lists nothing and ends with staging's hold. Empty dev reads
`dev = vX -> nothing to release`.

Every stage ends with one plain line, its hold: what holds the next step (the reporters' holds, joined), or that
nothing does (`nothing holds it`, `nothing to move into staging`, `nothing to release`, `nothing in work`,
`nothing reported` when no reporter is bound).

## Output

Text: the stages in order. A stage with nothing to list is one line, `NAME: SUMMARY -> HOLD`. Otherwise the summary
line, one card per item, then `  -> HOLD`. Reporters' items are always shown; core's commit lists show 10 lines
(`... N more (-v)`), the migrations only with `-v`. Problems come last, one line each, starting with `!`.

A card: `  ID TITLE [#####-----] 5/10 · STATE: DETAIL · AGE` (the parts an item lacks are left out; AGE is from
`since`: `4m`, `3h`, `2d`). `-v` adds the link under it.

JSON: `{"stages": [STAGE, ...], "problems": [TEXT, ...]}`, STAGE =
`{name, branch, ref, head, summary, count, items, holds, hold}` (`count`: how many commits the stage lists in all,
`null` when unknown; dev adds `not_in_staging`, the version stage `version`, the chains stage `reporters`). Every item carries `source`: `core` or the
reporter's script line.

## Adding a reporter (bundle authors)

A reporter is a Python script bound to the trigger `echo:status`, like any trigger: the bundle names it in its
manifest and delivers it.

```json
"triggers": [["echo:status", "scripts/tasks.py", "status"]]
```

A project can bind its own the same way: `python _echo/echo.py trigger add echo:status scripts/mine.py`.

Contract:

- Run from the repo root, with the binding's args, no stdin; env `ECHO_ROOT`, `ECHO_TRIGGER=echo:status`.
- Must finish within 10 seconds, read only (no fetch, no writes): status is run often and by hand. Every
  reporter runs at the same time as the others and as core's git reads.
- Exit 0 and print one JSON value on stdout: a report, or a list of reports (one per stage it knows about).

```json
{"stage": "chains",
 "items": [{"id": "#72", "title": "status-core", "state": "tests running", "detail": "#72 tests 4m",
            "link": "https://...", "since": "2026-12-10T12:00:00+00:00", "progress": {"done": 5, "total": 10}}],
 "holds": ["dev tests stale"]}
```

- `stage`: one of `chains`, `dev`, `staging`, `version`.
- `items`: what stands at that stage. `id` and `title` are required, non-empty text; `state` (a short word),
  `detail` (what is happening right now), `link`, `since` (ISO 8601; naive = UTC) are optional text; `progress`
  is optional `{done, total}`, whole numbers.
- `holds`: what holds the stage's next step, one plain sentence each; empty or absent when nothing does.

A missing script, a non-zero exit, a timeout, output that is not JSON or not this shape: the reporter's reports are
dropped and one problem line says which reporter and why (`! status reporter scripts/x.py: timed out after 10s`).
Status itself never fails on a reporter, a git or a config fault; they are problem lines too.

`python _echo/echo.py trigger run echo:status` runs the reporters as checks (exit codes only), handy to see one
fail.
