# From a task to a version: dev, staging, test actuality

Status: design, in discussion. Nothing built yet.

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
- **Owner check**: the stage is an agent that reads the work as its owner (see below).

## Decisions

### Chain hand-in (chain-end; built, #57)

- The chain's tests (`--task` against the dev branch), fast and medium only, budget 10 minutes. Over the budget:
  red, back to the chain-end agent (the chain owns its tests).
- The `tests-slow` task leaves the chain. Slow tests run at release. very-slow ones run only as the own tests
  of the work task that wrote them, and later at a special time (its rules: to design).
- Time left in the 10 minutes is filled (filler). Then the PR into the dev branch.
- As built (#57): a run whose only failures are too-slow runs those again alone (other tasks load the machine
  beside the hand-in; still too-slow alone, or no time left for that, goes back to the agent: it may be
  load); over the budget goes back to the agent to make the tests faster; the 10 minutes bound
  the chain's tests, the filler's at least 3 tests may run past them; a filler that did not run is written into the
  task. Slow tests run at release (built, #66).

### A work task's own tests (task type `tests`; built, #35)

- A `tests` task is made with the work task and has no model: in the work's slot a script runs the tests of the
  files the work changed (`run tests run --task`, every speed) within 5 minutes, then the project's tests but slow
  and very-slow (an unmeasured test counts as very-slow outside its task), within 5 minutes too.
- Red: the failures go into the work task (`tests`, `other tests`), the work repeats in its session, and the
  `tests` task runs again when the work is done; 99 rounds, then blocked.
- The work's own tests over the budget: red, the agent makes them faster.
- The project's tests over the budget are not the agent's fault: the agent picks the tests that matter
  (`run mattflow pick ID ...`, ids from `run tests list`) and from then on those run instead, within 3 minutes.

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
- Merges are merge commits: git tells that a merged branch is in the branch it went into (its head is an ancestor).
  The per-test maximum is still taken at merge time by the merger from the runs journal, which git does not hold.
- Kept next to the runs journal (`<git-common-dir>/echo-tests/`), local to the clone.

### Merge into dev (task type `merge-dev`; built, #60)

- One per chain, after chain-end. An agent merges the chain's PR into dev, no person involved.
- Conflicts: it resolves them; decay 0.2. When it changed anything, the tests of what it merged run again with
  the chain-end rules (10 minutes, fast and medium, filler).
- Fires `echo:merged-dev`.
- As built (#60): tier senior. The dev branch is merged into the chain's branch in a slot (a merge commit, never a
  rebase); the agent resolves the conflicts. "Changed anything": the chain's branch moved from where it was before
  that merge (dev had something new, or the agent committed), so a clean merge of new dev commits runs the tests
  too: two chains green apart can break together. Not concluded (a merge under way, a marker left in a file that was
  in conflict, dev's commit missing) or a change lost, the chain's or dev's side (a file one side changed ends as
  the other's version, or a line one side added is gone; the same helper runs for each side): back to the agent. A
  file the agent names in `changed_on_purpose` (saying why in its result) is spared both checks, e.g. a chain's fix
  superseded by dev's. One merge-dev at a time (until #53: prepare waited while another held a slot, unmerged):
  two chains tested against the same dev must not land unseen by each other. Dev is fetched before the tests and after
  them; what came in is merged and tested again (3 rounds, then later; conflicts: back to the agent). The tests are
  `--task` (the chain's own); a dev test over code the chain changed runs only when the filler picks it, and the
  filler runs only when the agent changed something: the real net for "nothing lost" is the mechanical check (both
  sides) plus those tests. Then push and merge the PR, a merge commit so git holds the chain's head as an ancestor
  of dev (`--merge`, merge-dev's result as the body, `--match-head-commit` HEAD: only the commit tested lands,
  `--delete-branch`). gh's local delete of the chain's branch fails while the slot holds it: that failure alone is
  tolerated once the PR is merged, the merge's steps delete the branch; any other failure after the merge is not a
  refused merge but the note `cleanup`, and the merge's steps retry the deletion (5 attempts, then blocked; the merge
  stands). A deletion touches a ref only at the head the PR really went in at (the merge commit's second parent,
  verified on a resume): origin goes with a lease, the local ref with a guarded `update-ref -d`. A ref that moved on
  is left and written down, and a merge head that cannot be verified leaves its refs for a person; gh's own
  `--delete-branch` runs inside gh and is not leased. The repository must allow merge commits (a repository
  setting), and before the next owner check
  "require linear history" must be off and no merge queue required on dev and on `chain/*` (the owner check's PR is
  merged into the chain first, in `accept`): the migration says so, and such a refusal, like a permission or a
  review, goes to a person at once (blocked). A merge queue refuses `--delete-branch` before merging (gh cannot do
  both), on a chain as well as on dev: blocked at once for a person too. The lock covers matt-flow's tasks only: a
  person merging into dev after the last fetch is closed by branch protection ("require branches to be up to date").
  Refused:
  closed, or a permission, review or base branch policy: blocked; dev moved with conflicts: back to the agent; else retried later without the agent
  (a script session, `merge_retry_seconds` times the attempts); 5 attempts, then blocked. After, each step once:
  `run tests merged CHAIN --into DEV [--conflicts]`, `echo:merged-dev CHAIN COMMIT` (the PR's merge commit from gh,
  dev's head as the fallback; neither known: not fired, written down), the chain's branch deleted; each step is
  written into the task and never undoes the merge. `run mattflow finish-merge TASK` reruns what a cut finish left.
- As built (#53): three tasks after chain-end instead of one, each holding the exclusion key `dev` (a type key in
  matt-flow's tasks.d; docs/design/exclusion.md). A key is handed along dependencies with no gap, so the key is
  held from merge-dev's start to land's done, and the runner starts no other holder of `dev` meanwhile: no prepare
  waits, no lock read from the tasks' fields. A blocked one keeps holding (finish it or drop it): before #53 a
  blocked merge-dev held nothing and a blocked release held no chain back; now one blocked merge-dev,
  post-merge-tests or land (five refusals of a flaky status check are enough), or one blocked release, stops every
  merge into dev in the project until a person acts: fix the cause and `run tasks move ID open`, or `run tasks move
  ID dropped`. A release holds `dev` through its staging merge and `version make` too, not only up to its push to
  dev: chains wait longer. plan, merge-dev's and the release's prepare refuse a tasks bundle without exclusion keys
  or an installed runner older than 20 (matt-flow has no lock of its own any more).
  - `merge-dev` (agent, tier senior): merges dev into the chain's branch in its slot, resolves conflicts keeping
    both sides; its finish is only the concluded-merge and lost-change check (back to the agent; no slot: blocked). Fields
    `post_merge` and `land` name the two tasks after it, `land` written last: it marks the shape, so a plan cut
    short between them is the old shape; the slot stays for them.
  - `post-merge-tests` (no model, a script session in merge-dev's slot): the tests above (dev fetched before and
    after, `--task`, chain-end's rules and budgets, filler only when the agent changed something). Red: back to
    merge-dev with the reason (its section `tests`), its rounds are counted here and blocked here after 99. Over the
    budget or too-slow: back to merge-dev too, every time (no round of them is counted). post-merge-tests and land
    open again, and run after it.
  - `land` (no model, a script session): dev fetched once more (conflicts: back to merge-dev; moved cleanly: the
    tests run again first, an attempt), push, the merge commit with `--match-head-commit` and `--delete-branch`
    (gh's local delete of the branch merge-dev's slot holds tolerated as above; a dev with linear history or a merge
    queue refuses the merge for a person, and a chain with either fails earlier, in `accept`), the refusals and
    retries above (counted on land), then merge-dev's slot freed (the release names the reservation it expects, so a
    slot re-reserved after a cut run is left alone; a genuine failure keeps it for the retry), `run tests merged`,
    `echo:merged-dev`, the branch deleted (each ref only while it still points at the head the merge landed; a
    failure reopens land for it). A land cut short or blocked runs again when moved to open, only what is
    left. Land is the chain's root: `run tasks release <land id>`.
  - Chains planned before (no field `land`) keep their single merge-dev, which still does it all in its finish
    (`finish-merge` stays for it) and holds `dev` too.

### Sync (task type `sync`; built, #62)

- A sync pulls dev into a running chain on request: the branches of the chain's work tasks in progress are merged
  too. Each task branch's tests run once at prepare, before that merge.
- After it, only a test that was green at prepare and is red now goes back to the sync's agent. A test that was
  already red is that task's unfinished work (it has not built it yet): the sync's result lists it and the task
  keeps it, and the sync does not wait for it. On the chain's branch any red goes back.

### Release (task type `release`)

- Released by a person. Strong model (Opus). A slot on the dev branch.
- Tests: every fast, medium and slow test, and every test tagged `staging` (a new tag: required at release),
  budget 30 minutes. very-slow: not here.
- Over 30 minutes: its job is to make the tests faster in its slot, commit, run again.
- Green: dev is merged into staging; core makes the version and fires `echo:new-version`.
- As built (#66): type `release` in matt-flow, tier senior by default (a type's `default_tier` in tasks.d: `run
  tasks add "Release" --type release` needs no tier). One at a time (a blocked one holds too). The slot holds the
  release's own branch release/<id> made from dev (dev may be checked out anywhere: the default dev == main); its
  runs count for dev through `tests merged` once it is pushed as dev. A merge-dev waits from a release's prepare to
  that push (since #53: the release type declares the keys `dev` and `staging`, so it holds both from its start to
  its done, a blocked one too, and no merge into dev runs during a release at all). The agent's first round: what came in, build, lint, the bump (field `bump`) when semver has no bump
  script; finish checks `version next` before the tests. Three runs share the budget (`--unmeasured`, `--not
  very-slow`, `--tag staging`: tests.py has no union; an unmeasured test would count as very-slow), so a very-slow
  test tagged `staging` runs too. No tests bundle, no test run or a test left unmeasured blocks: the gate never
  passes empty. Red goes back to the agent (5 rounds) and too-slow only runs again alone, as at the hand-in; the
  budget running out there counts as over it. Staging not in dev is merged in first. Tests dev added or removed
  while the release ran move the count it compares with. The agent's commits go unreviewed, so `git log --stat` of
  them is written into the task, and fewer tests than at the start blocks. Origin's dev is merged into the slot
  before the tests (conflicts: back to the agent); the agent's commits are pushed to dev after green (refused: dev
  is merged in and tested again, 3 rounds, then blocked). The staging merge happens where git allows it: the folder
  holding the staging branch (it must be clean; for echo the main checkout, as release.py did), else the slot; a
  conflict aborts it and blocks. `version make` exit 3 (nothing to release): the merge is pushed, no version. Then
  staging is merged back into dev (the version's commit and tag reach dev, so the next `version next` on dev and the
  next merge agree); dev moving meanwhile is merged and pushed again (3 rounds); a failure there is written down,
  never undoes the release. A block in the staging step leaves the slot on its branch; `mattflow finish-release
  TASK` reruns the finish and, with the tested commit kept, goes straight to that step. `run release` stays a manual
  bypass of the gate.
- Versioning schemes are core's, chosen in `_echo/config.json`: `semver` (major/minor/patch: the release agent
  picks the bump from what came into dev, unless a project script gives it), `calver` (date, plus a counter
  within a day), `counter` (1, 2, 3...). The version is the tag `v<version>` on staging. echo: `semver`, the
  bump from its migrations, as `release.py` does now.
- Projects subscribe to `echo:merged-dev`, `echo:new-version` and `echo:version-published` with their scripts
  (triggers, like `echo:pre-pr`). Order (built, #63): `echo:new-version VERSION BASE` first (prepare, may
  commit), then core tags the resulting HEAD and pushes, then `echo:version-published VERSION COMMIT` (publish).
  The tag comes after the prepare step so it marks the release commit without subscribers moving it. echo's own
  scripts: what `scripts/release.py` did (migrations/unreleased -> the version's folder, commit) on
  new-version, a GitHub release with the migrations on version-published.

### Actuality tasks (task type `tests-refresh`)

- After each merge into dev the runner looks at dev's actuality. When tests at or below 0.5 exist (5 merges
  without a run) and no refresh task is open, it makes a draft `tests-refresh`: the lowest tests but very-slow,
  picked by the filler rules, budget 10 minutes, on dev's HEAD, shuffled order.
- Drafts only: a person releases them.
- Each failed test: a draft task to fix it, with the commit it ran on.
- As built (#69): matt-flow's script `mattrefresh.py merged-dev CHAIN COMMIT` is bound to `echo:merged-dev` by
  matt-flow. "Tests" are those the filler can pick (measured, not very-slow, classified); the refresh task has no
  model and runs in a slot on its own branch `refresh/ID` at dev's head with `tests run --task --fill` (nothing of the
  branch is its own, so only the filler runs). Its runs go to dev's actuality through `tests merged refresh/ID --into
  DEV --no-decay` (a refresh merges no code: nothing decays). A filler that did not run, or a failing merge of its runs: blocked (slot and branch kept). A blocked refresh does not
  hold back the next draft; a dropped one pauses drafts for `draft_pause_hours` (24). Settings: `budget_refresh` (600 s). Fix tasks: the hand-in's helper (tier middle, no chain label).

### Groups and keeping tests fast

- The adapter's `list` reports each test's group, from the framework's structure; a category may override it.
- A parallel run splits by groups, never inside one.
- After a run the cost of each group is known (its time against the sum of its tests' times). The agent whose
  tests are expensive sees it with numbers in its session.
- Knowledge for agents that write tests: how to put a new test into an existing group that shares its
  preparation, and that tests clean up after themselves.
- The runner makes a draft "make the tests faster" when fast and medium take over 70% of the release budget, or
  when groups' overhead grows.
- As built (#69): the draft "make the tests faster" (tier middle) is made on each merge into dev by the same hook,
  when the load-adjusted medians of the fast and medium tests, summed and divided by `release_parallel` (1: a
  sequential run), add up to over 70% of `budget_release` (1800 s until the release task exists), and none is open.
  Groups' overhead is not looked at yet: not built, tracked as backlog task #360.

### Owner check

The stage is an agent that reads the work as the person who will own the code and writes OK or CHANGES with
notes. The notes reach the work agent as a teammate's words (the wording rule in tasks.md stays). No person is
involved; the old name said otherwise. Rename everywhere: task type `owner-check`, the work task's section
`owner notes`, docs and knowledge. It also merges the work's PR into the chain's branch, as now.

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
