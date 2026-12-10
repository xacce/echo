# From a task to a version: dev, staging, test actuality

Status: design, in discussion. Built: groups, owner check, dev and staging branches, versions (`new-version`), actuality and filler, chain
hand-in.

## Why

matt-flow ends a chain with a PR into main that a person merges, and the slow tests run on every chain. With
thousands of tests that does not scale: a run over the whole suite does not fit any budget, and nobody knows
which tests have not run for a long time. echo itself is developed outside these rails: it has neither the
tests, slots nor matt-flow bundles, and its ~265 unittest tests carry no speed tags.

The flow becomes: task -> chain branch -> dev (automatic) -> staging (a release, a new version). Every step runs
a bounded set of tests; the tests outside that set are picked by how long ago they ran.

## Terms

- **Dev branch**: the base development branch. Chains start from it and are merged into it. Config, core.
- **Staging branch**: the publishing branch. Whatever lands in it is a new version. May equal the dev branch.
  echo: dev = `dev`, staging = `main`.
- **Version**: a core concept. A merge into staging makes one; core gives it its number by the project's
  versioning scheme and fires `echo:new-version`.
- **Actuality** of a test: a number 0..1 per branch. A finished run (passed or failed) sets it to 1.
- **Group**: tests the framework runs together with one preparation (an NUnit fixture, a unittest class, a Rust
  test binary, a Unity assembly). The adapter reports it.
- **Filler**: tests picked automatically into the time a run has left.
- **Owner check**: the stage that reads the work as the person who will own the code (see below).

## Decisions

### Chain hand-in (chain-end)

- The chain's tests (`--task` against the dev branch), fast and medium only, budget 10 minutes. Over the budget:
  red, back to the chain-end agent (the chain owns its tests).
- The `tests-slow` task leaves the chain. Slow tests run at release. very-slow ones run only as the own tests
  of the work task that wrote them, and later at a special time (its rules: to design).
- Time left in the 10 minutes is filled (filler). Then the PR into the dev branch.

### Filler

- At least 3 tests, always: when the window is smaller, it grows to fit 3. More while the window lasts.
- Pick: the test with the lowest actuality on the dev branch. Then other tests of its group, lowest actuality
  first, up to 50% of the time left. Then the next lowest test outside that group, and so on. Times are the
  tests' last times, else their speed limits.
- The filler runs in a shuffled order (where the adapter can order tests). A test whose result depends on the
  order gets a draft task "the test leaks state", with the commit.
- Outcomes never stop the pipeline:
  - failed: a draft task to fix it, with the commit it failed on;
  - over its own speed limit: too-slow, as anywhere;
  - killed because the window ended: nothing is marked, its actuality does not change.

### Actuality

- Kept per branch. A run that finished sets the test's actuality on that branch to 1; a killed run changes
  nothing.
- Merge of a branch into dev: for each test dev takes the maximum of the two; then every test that did not run
  in that PR's pipeline loses 0.1 (0.2 when the merge had conflicts). Floor 0.
- Only merges into dev decay. Merges into a chain branch and into staging do not.
- Squash merges leave no ancestry, so the maximum is taken at merge time by the merger, not read from git.
- Kept next to the runs journal (`<git-common-dir>/echo-tests/`), local to the clone.

### Merge into dev (task type `merge-dev`)

- One per chain, after chain-end. An agent merges the chain's PR into dev, no person involved.
- Conflicts: it resolves them; decay 0.2. When it changed anything, the tests of what it merged run again with
  the chain-end rules (10 minutes, fast and medium, filler).
- Calls `run tests merged CHAIN --into dev` (`--conflicts` when it resolved some) in the clone where the chain's
  tests ran. A forgotten call is silent (dev keeps its values, nothing decays), so when it cannot call it (no
  such clone, no such branch) the task fails loudly (blocked), never merges on without it.
- Fires `echo:merged-dev`.

### Release (task type `release`)

- Released by a person. Strong model (Opus). A slot on the dev branch.
- Tests: every fast, medium and slow test, and every test tagged `staging` (a new tag: required at release),
  budget 30 minutes. very-slow: not here.
- Over 30 minutes: its job is to make the tests faster in its slot, commit, run again; 3 rounds, then blocked.
- Green: dev is merged into staging; core makes the version (`echo.py new-version`, built): tag `v<version>` on
  HEAD, fire `echo:new-version` (subscribers may commit and move the tag, never push), push staging and the tag
  (the core is the only one that pushes), fire `echo:version-published`. A failed subscriber or push leaves the
  version pending until `new-version --resume`; README, section Versions, is the full flow.
- Versioning schemes are core's, chosen in `_echo/config.json`: `semver` (major/minor/patch: the release agent
  picks the bump from what came into dev, unless a project script gives it), `calver` (date, plus a counter
  within a day), `counter` (1, 2, 3...). The version is the tag `v<version>` on staging. echo: `semver`, the
  bump from its migrations, as `release.py` does now.
- Projects subscribe to `echo:merged-dev`, `echo:new-version` and `echo:version-published` with their scripts
  (triggers, like `echo:pre-pr`). echo's own script `scripts/release.py`: on `echo:new-version` migrations/unreleased
  -> the version's folder, VERSION (an output of the tags), commit, tag moved onto it; on `echo:version-published`
  a GitHub release with the migrations.

### Actuality tasks (task type `tests-refresh`)

- After each merge into dev the runner looks at dev's actuality. When tests at or below 0.5 exist (5 merges
  without a run) and no refresh task is open, it makes a draft `tests-refresh`: the lowest tests but very-slow,
  picked by the filler rules, budget 10 minutes, on dev's HEAD, shuffled order.
- Drafts only: a person releases them.
- Each failed test: a draft task to fix it, with the commit it ran on.

### Groups and keeping tests fast

- The adapter's `list` reports each test's group, from the framework's structure; a category may override it.
- A parallel run splits by groups, never inside one.
- After a run the cost of each group is known (its wall time against the sum of its tests' times) and kept with
  the runs; it weighs the group in the next split. The work agent gets its own groups' numbers as a note on its
  work task when the tests go green (read by the owner check and later rounds), not as red.
- Knowledge for agents that write tests: how to put a new test into an existing group that shares its
  preparation, and that tests clean up after themselves.
- The runner makes a draft "make the tests faster" when fast and medium take over 70% of the release budget, or
  when groups' overhead grows.

### Owner check (was `human-check`)

The stage is an agent that reads the work as the person who will own the code and writes OK or CHANGES with
notes. The notes reach the work agent as a teammate's words (the wording rule in tasks.md stays). No person is
involved; the old name said otherwise. It is task type `owner-check`, and its notes go into the work task's
section `owner notes`. It also merges the work's PR into the chain's branch, as now.

### Studio

- A tests list: id, group, speed, actuality on dev, last run and its commit.
- Draft tasks are shown too.

### echo on the rails

First, as one ordinary PR: a unittest adapter, the tests, slots and matt-flow bundles installed in echo, every
test tagged by its measured time, the `dev` branch. Everything else here then goes through matt-flow chains on
echo itself.

## Later

- The special time for very-slow tests.
- Tests for migrations and upgrades of echo.
