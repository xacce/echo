# `echo status`: one picture of the pipeline

Status: built (#99). Code: `echo_lib/status.py`.

`python _echo/echo.py status` prints where work stands and what holds it. `--json` gives the same data, shaped as
the three blocks; `-v` adds the units' links.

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
done, not in dev: 1 branch(es) origin/dev lacks
  chain/open · #72 status-core · 2026-12-08
  -> nothing holds them
in dev, not in a version: 3 since v1.0.0, 2 not in staging
  origin/dev @1a2b3c4 · staging origin/main @5d6e7f8 · v1.0.0; next 1.1.0 (1 unreleased migration(s))
  #6 Finish: feature B · 2026-12-04 · chain/login, not in staging
  #5 Finish: feature A · 2026-12-03
  fix: after release · 2026-12-02
  migration task-5.md: Run the thing. (minor)
  staging:
    #123 Release
      blocked: the tests fail at dev
  -> held: dev red (1 failed)
! status reporter scripts/x.py: timed out after 10s
```

1. **In work**: one card per unit a reporter gives (stage `work`): id, title, a plain progress bar (`progress`),
   and one line of what happens now (`STATE: DETAIL`, e.g. `#73 идёт`, `#73 blocked: <reason>`, `ждёт: <reason>`;
   the text is the reporter's). No list of the unit's tasks, no colors. Ends with its hold.
2. **Done, not in dev**: every branch, local and origin's, but dev and staging, that is not merged into dev: it has
   commits dev lacks (`git log DEV..BRANCH` is not empty). Nothing else is compared: merge-dev merges and deletes
   the branch, and the leftovers from before dev are cleaned once, separately. A line: the branch, its unit (the
   reported unit whose `branch` it is), its last commit date; newest first. A local branch and origin's at the same
   head are one line, under the local name; at different heads, two. By this rule a unit's branch in work shows in
   both blocks 1 and 2. Ends with its hold (`nothing holds them`: they wait for the merge).
3. **In dev, not in a version**: every commit of dev after the last version tag on staging, one line each (subject
   and date; the first-parent line, so a merge stands for the branch it merged), after a line with the dev and
   staging heads, the version and the next one, and then the unreleased migrations (migrations/unreleased/ on dev),
   one line each. Ends with the next release's hold. Dev and staging one branch: `main @abc = staging`; empty:
   `none, dev = v1.0.0 -> nothing to release`. No version tag yet: the block lists dev's whole first-parent
   history, one line each, with no cap: thousands of lines on an old repo that adopts echo before its first tag.
   The next version is shown for semver only when migrations/unreleased/ names a bump (status is read only and
   never runs the `versioning.bump` script); otherwise `python _echo/echo.py version next` gives it.

   Reporters add to this block: a stage `dev` item that names a `commit` (full sha) is not a card: its `detail`
   (and `-v` link) hangs on that commit's line, one line per merge; every item on that commit is kept. Other `dev`
   items are cards after the migrations. Then, under the line `staging:` (the label the `staging_report` carries,
   not a word a view writes), stage `staging` (the release task and its state; the tests at the staging head), cards
   one level deeper.

Problems come last, one line each, starting with `!`. A branch is read at origin's ref when the clone has one
(`origin/dev`, as of the last fetch; status never fetches), else at the local branch.

## Holds

All three blocks end with one plain line, their hold: what holds the next step (the reporters' holds, joined:
`held: ...`), or that nothing does: `nothing holds them`, `nothing in work`, `nothing reported` (no reporter bound)
for block 1; `nothing holds them` for block 2 (`unknown, no dev branch` / `unknown: see the problem below` when it
has none); `nothing holds it`, `nothing to move into staging`, `nothing to release` for block 3. Block 3 joins
what dev's and staging's reporters hold: `held: dev red (2 failed)` reads that the release waits for its dev tests
to pass; `held: dev red (1 over the limit)` that one went over its time limit. A run older than the dev head's tree
(stale) is named in the tests card but does not hold the release: no flow runs every test at every head.

## JSON

`{"in_work": WORK, "not_in_dev": BRANCHES, "in_dev": DEV, "problems": [TEXT, ...]}`, what the text shows and
nothing else; the text is drawn from it alone (`render`).

- WORK = `{title, summary, reporters, items, holds, hold}`; `reporters`: how many are bound; every item carries
  `source`, the reporter's script line; `title` is the block's name.
- BRANCHES = `{dev, title, items, summary, hold}`; `dev`: the ref compared with; `items`: `[{branch, head, since,
  unit}]`, `null` when unknown (no dev branch, a git fault); `title` and `summary` are the block's line and `hold`
  what holds them (nothing does: they wait for the merge), all core's words.
- DEV = `{title, dev, staging, same_as_staging, version, next, count, not_in_staging, commits, migrations, items,
  holds, staging_report, summary, hold, where, version_known}`; `dev` and `staging` are `{branch, ref, head}`;
  `count` is `null` when unknown; `commits`: `[{commit, id, title, since, items?}]`; `migrations`: `[{id, title,
  bump}]`; `items`: the reporters' `dev` items that name no commit of `commits`; `staging_report`: `{items, holds,
  label}`, the reporters' `staging` items under core's label (`label`, not a word a view writes); `where` is core's
  heads/version/next/migrations line; `title` is the block's name.

A reporter's `dev` item that names a commit (its full sha) is not in `items`: it hangs on that commit as
`commits[i].items` (a list: two reporters on one commit both stay), the one join both the text and Studio use.
`render()` and Studio's Pipeline tab lay this JSON out and add no words of their own.

Studio's Pipeline tab is this JSON and nothing else (docs/design/studio.md): its three blocks, in work -> done, not
in dev -> in dev, not in a version, and no data of its own.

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
- Exit 0 and print one JSON value on stdout (UTF-8): a report, or a list of reports (one per stage).

```json
{"stage": "work",
 "items": [{"id": "#72", "title": "status-core", "state": "#73 blocked", "detail": "needs a review",
            "branch": "chain/status", "link": "https://...", "since": "2026-12-10T12:00:00+00:00",
            "progress": {"done": 5, "total": 10}}],
 "holds": ["dev red (1 failed)"]}
```

- `stage`: `work` (the units in work: block 1), `dev` (block 3: chains merged into dev, not yet in staging) or
  `staging` (block 3 too: the release task and the staging head).
- `items`: `id` and `title` are required, non-empty text; `state` and `detail` (what happens now: the card's
  second line, `STATE: DETAIL`), `branch` (the unit's branch: names it under "done, not in dev"), `commit` (a full
  sha: a `dev` item hangs its detail and link on that commit's line), `link` (shown with `-v`), `since` (ISO 8601)
  are optional text; `progress` is optional `{done, total}`, whole numbers.
- `holds`: what holds the stage's next step, one plain sentence each; empty or absent when nothing does.

A missing script, a non-zero exit, a timeout, output that is not JSON or not this shape: the reporter's reports are
dropped and one problem line says which reporter and why (`! status reporter scripts/x.py: timed out after 10s`).
Status itself never fails on a reporter, a git or a config fault; they are problem lines too.

`python _echo/echo.py trigger run echo:status` runs the reporters as checks (exit codes only), handy to see one
fail.
