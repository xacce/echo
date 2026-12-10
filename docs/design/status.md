# `echo status`: one picture of the pipeline

Status: built (#99). Code: `echo_lib/status.py`, `echo_lib/indev.py`.

`python _echo/echo.py status` prints where work stands and what holds it. `--json` gives the same data; `-v` lists
every commit, migration and link.

Core is agnostic: it knows units of work only as reporters report them (a chain, or a task outside any chain: the
same card), and branches from `branches` in `_echo/config.json` (both default to the repo's main branch). It knows
nothing of task types, tiers, models or tests. Bundles report into it; details stay in their own views.

## The three blocks

```
in work: 2 unit(s)
  #72 status-core [#####-----] 5/10
    #73 идёт
  #80 lone task [#####-----] 1/2
    ждёт: dev tests stale
  -> nothing holds them
not in dev: 2 of 4 branch(es), vs origin/dev
  chain/open · #72 status-core · not in dev · 2026-12-08
  chain/partly · in dev, 1 file(s) differ · 2026-12-07
in dev, not in a version: 5 since v1.0.0, 4 not in staging
  origin/dev @1a2b3c4 · staging origin/main @5d6e7f8 · v1.0.0; next 1.1.0 (1 unreleased migration(s), minor)
  #8 Finish: partly · 2026-12-10
  ...
  -> held: dev tests stale
! status reporter scripts/x.py: timed out after 10s
```

1. **In work**: one card per unit a reporter gives (`chains` stage): id, title, a plain progress bar (`progress`),
   and one line of what happens now (`STATE: DETAIL`, e.g. `#73 идёт`, `#73 blocked: <reason>`, `ждёт: <reason>`;
   the text is the reporter's). No list of the unit's tasks, no colors. Ends with the hold.
2. **Not in dev**: every branch, local and origin's, but dev and staging, that dev lacks in full, newest first: the
   branch, its unit (the reported item whose `branch` it is), `not in dev` or `in dev, N file(s) differ`, its last
   commit date. Empty: `none, all N branch(es) are in dev`.
3. **In dev, not in a version**: dev's first-parent commits since the last version tag on staging, one line per
   merged branch or squashed unit (subject and date; 10 lines, `... N more (-v)`), after a line with the dev and
   staging heads, the version, the next one and the unreleased migrations (listed with `-v`). Ends with the hold of
   the next release. Dev and staging one branch: `main @abc = staging`; empty: `none, dev = v1.0.0 -> nothing to
   release`.

Problems come last, one line each, starting with `!`.

A branch is read at origin's ref when the clone has one (`origin/dev`, as of the last fetch; status never fetches),
else at the local branch.

## Not in dev

Pure git, no marks or task types. For every branch head:

- an ancestor of dev: in dev;
- else (squash merges) the diff merge-base..branch is cut by file, and each file's stable patch id
  (`git patch-id --stable`) is looked for among the same file's diffs in dev's commits since that merge base: all
  files found, in dev; some, `in dev, N file(s) differ` (a conflict resolved at the merge); none, `not in dev`. A
  branch that changes nothing is in dev.

A local branch and origin's at the same head are one line, under the local name; at different heads, two.

It must be fast: what git said is kept in `<git dir>/echo-status-cache.json` by commit: the heads found in dev, the
verdict per branch head and dev head, the file patch ids of each dev commit and branch diff. A run asks git only
about new heads and new dev commits. A cache that cannot be read or written is asked again; it is never wrong for a
commit, since commits do not change.

## Holds

Every stage ends with one plain line, its hold: what holds the next step (the reporters' holds, joined:
`held: ...`), or that nothing does (`nothing holds it`, `nothing holds them`, `nothing to move into staging`,
`nothing to release`, `nothing in work`, `nothing reported` when no reporter is bound). Block 3 shows dev's hold,
which is the next release's: the holds reported for dev, staging and version.

## JSON

`{"stages": [STAGE, ...], "branches": BRANCHES, "problems": [TEXT, ...]}`.

- STAGE = `{name, branch, ref, head, summary, count, items, holds, hold}` for `chains`, `dev`, `staging`,
  `version` in order. `count`: how many first-parent commits the stage has since the last version, `null` when
  unknown. Dev adds `not_in_staging` and `same_as_staging`, version `version`, chains `reporters` (how many are
  bound). Every item carries `source`: `core` or the reporter's script line.
- BRANCHES = `{dev, checked, items: [{branch, ref, head, since, found, files, state, unit}]}`, `null` when dev is
  unknown.

The text is drawn from this data alone (`render`), so `--json` and the text always agree.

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
- Exit 0 and print one JSON value on stdout (UTF-8): a report, or a list of reports (one per stage it knows about).

```json
{"stage": "chains",
 "items": [{"id": "#72", "title": "status-core", "state": "#73 blocked", "detail": "needs a review",
            "branch": "chain/status", "link": "https://...", "since": "2026-12-10T12:00:00+00:00",
            "progress": {"done": 5, "total": 10}}],
 "holds": ["dev tests stale"]}
```

- `stage`: one of `chains` (the units in work), `dev`, `staging`, `version`.
- `items`: what stands at that stage. `id` and `title` are required, non-empty text; `state` and `detail` (what
  happens now: the card's second line, `STATE: DETAIL`), `branch` (the unit's branch: names it under "not in dev"),
  `link` (shown with `-v`), `since` (ISO 8601; naive = UTC) are optional text; `progress` is optional
  `{done, total}`, whole numbers.
- `holds`: what holds the stage's next step, one plain sentence each; empty or absent when nothing does.

A missing script, a non-zero exit, a timeout, output that is not JSON or not this shape: the reporter's reports are
dropped and one problem line says which reporter and why (`! status reporter scripts/x.py: timed out after 10s`).
Status itself never fails on a reporter, a git or a config fault; they are problem lines too.

`python _echo/echo.py trigger run echo:status` runs the reporters as checks (exit codes only), handy to see one
fail.
