# echo

Project knowledge for coding agents, split by **tag** and **area**, plus project rules kept by scripts.

The core keeps the project's areas and tags (each with a description) and its rules. Rules that must hold are
**checks**: Python scripts bound to **triggers** (git hooks and echo events). Ready-made sets of knowledge,
checks and tools come as **bundles**.

The **catalog** bundle replaces `CLAUDE.md` as the agents' knowledge: an agent picks its task's tags and areas
from the index (`python _echo/echo.py index`) and gets back only the matching knowledge. While working it leaves **hints** and
**requests** for new areas/tags; the user reviews them with an agent and only then do they become knowledge.
Every change is journaled and bound to a commit. The catalog is optional: without it agents work from
`CLAUDE.md` / `AGENTS.md` as usual.

Requirements: Python 3.10+, git. `gh` for the `pr` bundle; the `tests` bundle installs `psutil` (pip, user site).

## Install into a project

```
git clone https://github.com/xacce/echo
python echo/echo.py install <path-to-your-repo> [--bundle NAME ...]
```

This copies `_echo/` into your repo: the tool (`echo.py`, `echo_lib/`, bundle sources in `bundles/`), the
project's data and the `core` bundle. `--bundle catalog` (or `bundle install catalog` later) adds:

- one line in `CLAUDE.md` and `AGENTS.md` that tells agents to run `python _echo/echo.py index` (files are created
  if missing);
- `.claude/skills/echo/` and `.claude/skills/echo-hints/` — skills for Claude Code agents;
- `_echo/base.json` (the built base) in your `.gitignore`.

Your data (areas, tags, knowledge, hints, history, checks) is kept on every install. A project that already
has `_echo/index.md` from an echo before the catalog bundle gets the catalog installed by `install`, with all
its knowledge.

Commit everything under `_echo/`, `.claude/skills/echo*`, `CLAUDE.md`, `AGENTS.md` to your repo.
Git hooks are local to each clone: after cloning run `python _echo/echo.py trigger install`
(`prompt` warns when they are missing).

With the catalog, run `python _echo/echo.py migrate`: it lists what the project must change (nested `CLAUDE.md` /
`AGENTS.md` move into echo knowledge, missing descriptions, ...). Hand the list to your agent.

### Private mode

You alone use echo in a shared repo; the team works as before:

```
python echo/echo.py install <path-to-your-repo> --private [--bundle NAME ...]
```

- `_echo/` is committed as usual (with `_echo/config.json`: `mode: private`); `_echo/.gitattributes` marks its
  files generated, so GitHub folds them in PR diffs.
- With the catalog, the link to the index goes to `CLAUDE.local.md` (with `@AGENTS.md` first in an `AGENTS.md`-only repo:
  Claude Code skips `AGENTS.md` once `CLAUDE.local.md` exists), the skills to `.claude/skills/echo*`. Both are
  ignored in `.git/info/exclude`, per clone, on every branch; the team's `.gitignore` is not touched.
  `CLAUDE.md` / `AGENTS.md` carry no link, so neither the team's agents nor Codex see echo.
- On top of a shared install, `--private` removes the link from `CLAUDE.md` / `AGENTS.md` (an emptied file is
  deleted) and untracks `.claude/skills/echo*`; commit that.
- `migrate` and the catalog check leave nested `CLAUDE.md` / `AGENTS.md` alone: they are the team's.
- Each worktree gets its local files from `python _echo/echo.py local`, bound to `git:post-checkout`; slots write
  them on creation. A failing `post-*` hook never fails the git command. On a new clone: `python _echo/echo.py
  local` and `trigger install`.
- `core.hooksPath` on the team's tracked hooks: echo writes no hooks there, install says so; commit checks then
  do not run, and a new worktree needs `python _echo/echo.py local`.
- Team linters, spellcheck or CI that scan the whole tree also see `_echo/` (Python, Markdown): exclude it there
  if they complain.

## Update echo

```
git -C <echo-clone> pull
python <echo-clone>/echo.py install .
python _echo/echo.py migrations          # steps from every version since the last update
python _echo/echo.py migrations done     # after doing them
```

Echo has a version (`VERSION`, copied to `_echo/VERSION`). Every release comes with migrations: short steps
for the agent that updates a project (`migrations/<version>/*.md`). `_echo/migrated` is the version the project
has migrated to; until `migrations done` the `core` check fails commits and `migrate` lists them.
`python _echo/echo.py version` shows both.

## Set up the project

All commands run from your repo root. Areas and tags are the core's; texts and `prompt` are the catalog's:

```
python _echo/echo.py area add server "Relay server code."     # areas are local to the project
python _echo/echo.py area add server.net "Server networking."  # areas nest by dots; the parent comes first
python _echo/echo.py tag add tests "Task writes or fixes tests."  # description <= 50 chars: when it is yours
python _echo/echo.py bundle install catalog
python _echo/echo.py set server "Relay server, authoritative state."            # common text of the area
python _echo/echo.py set server --tag tests "Use EditMode tests; no sleeps."     # text of a tag in the area
python _echo/echo.py set server --tag tests "No mocks." --file team.md          # another author's file
python _echo/echo.py set '*' --tag tests "Name tests after the behavior."       # tag text for any area
python _echo/echo.py prompt --area server --tag tests
```

Or tell your agent: "add area X and tag Y, describe them so-and-so" — that is your consent, the change is
live immediately.

Areas nest by dots to any depth (`server`, `server.net`, `server.net.relay`): a child needs its parent, removing
an area removes its subtree, tags do not nest. `prompt --area server` prints the text of `server` itself and
lists its children; the agent asks again with the full path of the child it needs. An area may have several
knowledge files (authors, bundles): `prompt` serves them together, in file-name order.

Limit: what `prompt` serves for one area and tag (the area's common text plus the tag's text, from all its
files) is at most 200 non-blank lines, each at most 500 chars. Over it, `set` and bundle installs are refused
before anything changes: it needs your decision (split the area into children, or the text).

## Search

Catalog bundle. `python _echo/echo.py search deploy` (one or two words) prints the knowledge that matches from
every area and tag, best first: at most 5 texts in full, more as `area / tag` lines. A text is found by its
search keys, its area and tag names and its own words; a text whose only match is a word somewhere in it is
shown only when nothing better matched. The keys are written by a cheap model: `python _echo/echo.py keys`
(needs the `agents` bundle; default claude haiku, `--backend opencode --model ...` for another) runs it on every
text that changed since and saves `_echo/search/AREA/TAG.json` (one file per text), which you commit. Search runs no model. `stats`
shows what agents searched for and what found nothing.

## Index: what agents read first

Catalog bundle. `python _echo/echo.py index` prints every tag and top-level area with its description and says how
to call `prompt`. It is made from the dictionaries each time, no file is kept: branches that add areas or tags never
conflict over it. `CLAUDE.md` and `AGENTS.md` only tell agents to run it, so they stay small.

## Skills

Catalog bundle. A skill is a folder `_echo/skills/<name>/` with `SKILL.md` (frontmatter `name`, `description`) and any files
it needs; no size limit. `skill bind` binds it to an area and a tag (`*` = any), a file per binding in `_echo/bindings/`. `prompt`
lists the skills bound to the task's areas and tags, each as its `SKILL.md` path and description; the agent
reads the ones it needs.

```
python _echo/echo.py skill add path/to/tdd                  # copy the folder into the catalog
python _echo/echo.py skill bind tdd --tag code              # any area
python _echo/echo.py skill bind review --area server --tag merge
python _echo/echo.py skill list
```

## Branches

Two branches are core settings, `branches` in `_echo/config.json`: `{"branches": {"dev": "dev", "staging": "main"}}`.
The dev branch is where development goes: `pr start`, slots, `tests --task` and matt-flow chains start from it, and
PRs go into it. The staging branch is the publishing one: what lands in it is a release. Both default to the repo's
main branch, so a project that sets nothing works as before. A branch must exist on origin (a missing one is
reported with the `git push` that creates it, an unreachable origin as itself). `dev` and `staging` are read; a role
a newer config adds is ignored by an older core. The setting lives in the main checkout's `_echo/config.json`, like
`pr.gh_user`, not in a slot's older copy. A PR may not be opened from the staging branch; `new-version` makes a
version there (see Versions). Plain pushes (the pre-push check) are allowed to main, the dev branch and the staging
branch (`new-version` pushes it), not to task branches.

## Versions

A project's versions are the core's: `versioning` in `_echo/config.json` picks the scheme, and a version is the tag
`v<version>` on the staging branch.

| scheme | versions | next |
|---|---|---|
| `semver` | `X.Y.Z` | the highest tag bumped by `--bump patch\|minor\|major`, else by the script in `bump` |
| `calver` | `YYYY.MM.DD.N` | today (UTC), N counts the versions within the day |
| `counter` | `1`, `2`, ... | the highest plus one |

```json
{"versioning": "counter"}
{"versioning": {"scheme": "semver", "bump": "scripts/bump.py"}}
```

The bump script (a path inside `_echo/` written with `/`, then its args) prints `patch`, `minor` or `major`; a
failure stops the version with its output. Versions of another scheme are ignored, so a project that switches its
scheme starts the new one from its first version.

`python _echo/echo.py new-version [--bump B] [--dry-run]` prints the next version: stdout carries the version and
nothing else (`V=$(python _echo/echo.py new-version)`), the rest goes to stderr. Off the staging branch it only
prints. On the staging branch it makes it, in this order, and the core is the only one that pushes:

1. Checks: nothing uncommitted, origin's tags fetched, the branch not behind origin, no version made here and left
   unpushed, HEAD not a version yet (of any scheme).
2. The tag `v<version>` on HEAD, then `echo:new-version VERSION COMMIT`. A subscriber may commit on top (a changelog,
   a version file) and move the tag onto its commit; it never pushes.
3. The staging branch and the tag pushed to origin. A rejected push leaves the version pending, as below.
4. `echo:version-published VERSION COMMIT` (COMMIT: where the tag is now): what goes out after the push, e.g. a
   GitHub release.

A failed `echo:new-version` subscriber or a rejected push leaves the version made here and not on origin (pending):
every later `new-version` on staging refuses and names it (`--dry-run` prints the number and names it on stderr;
offline it reads no origin), until `new-version --resume VERSION` fires `echo:new-version` again, pushes and
publishes. `--resume` takes only that pending version (without origin: the newest one), never one origin has. A
version tag that sits on another commit here than on origin stops `new-version` until it agrees. A failed
`echo:version-published` subscriber happens after the push: the version is out, and the command prints the
`trigger run echo:version-published -- VERSION COMMIT` that publishes again. A rerun fires every subscriber of the
event, not only the failed one, so each must skip what it has already done.

## Triggers and checks

`_echo/triggers.txt` binds scripts to triggers, one per line: `TRIGGER SCRIPT [ARG ...]` (shell-quoted), the
script path relative to `_echo/`. Triggers are git hooks (`git:pre-commit`, `git:commit-msg`, ...) and echo
events run by echo scripts: `echo:pre-pr` (before `pr open` pushes; a failure stops it), `echo:post-pr`
(after the PR is opened), `echo:dictionary-changed` (an area or tag was added, described or removed; args
`KIND ACTION NAME [--ref=ID]`), `echo:bundles-changed` (after a bundle install, upgrade or remove) and
`echo:knowledge-changed` (the catalog's `set`; args `AREA TAG PATH REF`, TAG and REF may be empty) and
`echo:new-version` (`new-version` made a version; args `VERSION COMMIT`) and `echo:version-published` (after
`new-version` pushed it; args `VERSION COMMIT`).

```
python _echo/echo.py trigger add git:pre-commit checks/max_file_lines.py 800
python _echo/echo.py trigger install          # write hook stubs (respects core.hooksPath)
```

A check is any Python script: it runs from the repo root, gets its binding args, then the hook's args and
stdin; exit code 0 is OK, anything else is an error and its output is the message. Each script decides what
to check (staged files, the whole repo, ...). All scripts of a trigger run, then all errors are printed and
the hook fails if there is at least one. A hook you already had is kept as `<hook>.local` and runs first.

## Bundles

A bundle is knowledge, scripts and trigger bindings that echo ships. Once installed, it is ordinary project
content; `_echo/bundles.json` remembers what each bundle delivered so it can be upgraded or removed.

```
python _echo/echo.py bundle list
python _echo/echo.py bundle install slots         # also installs what it includes (pr, core, catalog)
python _echo/echo.py bundle install NAME --area tests=qa    # an area `tests` the bundle creates is `qa` here
python _echo/echo.py bundle upgrade [NAME ...]    # to the versions in _echo/bundles/
python _echo/echo.py bundle remove slots
```

`--area FROM=TO` (repeatable, also on `install REPO --bundle NAME`, for the last bundle) puts an area the
bundle creates under your name, its children with it (`tests=qa.tests` puts `tests.unit` at `qa.tests.unit`;
the parent `qa` must exist); the mapping is kept for upgrades. An area your project already has keeps its
description; bundle knowledge joins the project's text of the area, and an install or upgrade that would take
an area and tag over the 200-line limit is refused before anything changes. Removing a bundle whose area has
children the project added is a conflict.

If the project changed something a bundle delivered, `upgrade`/`remove` change nothing and list the
conflicts; rerun with `--keep` (keep the project's version) or `--take` (take the bundle's).

| Bundle | What |
|---|---|
| `core` | tags `code`, `feature`; check: areas and tags described, echo migrations applied |
| `catalog` | knowledge by area and tag in place of `CLAUDE.md`: index, `prompt`, hints, stats, catalog skills, skills `echo` / `echo-hints`; check: links, layout of `_echo/`, knowledge, no nested CLAUDE.md / AGENTS.md |
| `pr` | (+core, catalog) tags `pr`, `merge`; tasks run on a branch and end with a PR opened by `run pr open` |
| `slots` | (+pr) tasks work in reserved worktree slots; a PR frees the slot |
| `file-limits` | check: a staged source file has at most 800 lines |
| `unity-limits` | (+file-limits) check: a touched Unity assembly (.asmdef) has at most 10000 lines |
| `dotnet-limits` | (+file-limits) check: a touched .csproj has at most 10000 lines |
| `rust-limits` | (+file-limits) check: a touched crate has at most 10000 lines in `src/` |
| `tests` | (+pr) tag `tests`; a test's speed is measured from its runs (never tagged), load tags, limits scale with the machine's load (psutil), passed runs are not repeated, a PR needs its task's tests passed; each test's actuality per branch, merges decay the dev branch's; `run --fill` fills a run's time left with the least actual tests |
| `tests-dotnet` | (+tests) .NET tests (NUnit, xUnit, MSTest) from C# sources, run with `dotnet test` |
| `tests-python` | (+tests) Python unittest tests from the sources, tags by `@tags(...)`, a class per process |
| `agents` | `run agents call|batch`: claude, codex, opencode (or a project script) agents by model and effort, alone or in parallel; session ids and resume for every backend; codex and opencode found outside PATH on Windows |
| `agentic-code-analysis` | (+agents) `run analysis`: profiles (prompt + JSONL schema); scripts split code into units, agents report, a script validates and merges |
| `analysis-gate` | (+agentic-code-analysis, pr) `pr open` refuses while a blocking problem sits on a line the PR changed |
| `tasks` | (+core, catalog) area `tasks`; `run tasks`: tasks with dependencies, fields, sections, extensible statuses, findings, triggers |
| `runner` | (+tasks, agents, studio, problems) `run runner`: one runner per project runs ready tasks with agents, in parallel, for as long as they take |
| `studio` | `run studio`: one local page per machine (http://echo.localhost:4747) with every runner that ever started, alive or not; a project's tasks with filters and its task graph; start and stop runners from it. Runners install and update it; autostart at logon, no admin rights |
| `matt-flow` | (+tasks, slots, mattpocock-skills, catalog, problems) area `tasks.plan`: a spec becomes a chain of tasks (`run mattflow plan`); each is worked in a slot, gets its test wishes, its tests run as a task (red: back to the agent), a PR into the chain's branch and an owner check; the chain's fast and medium tests and the filler at its end; the chain starts from the dev branch and ends with a PR into it |
| `problems` | (+catalog) area `problems`: `run problems add|list|close`: red flags any script records (a session resumed past its cache TTL); Studio shows the open ones in red |
| `mattpocock-skills` | (+catalog) [Matt Pocock's skills](https://github.com/mattpocock/skills) (grilling, spec, tickets, TDD, code review, ...) as catalog skills, not bound |

Bundle source: `bundles/<name>/bundle.json` (`name`, `version`, `description`, `includes`, `tags`, `areas`,
`triggers`, `skills`: `[NAME, AREA, TAG]` bindings, `link`: a line for `CLAUDE.md` / `AGENTS.md`, `generated`:
files under `_echo/` the bundle's scripts write, deleted on remove) and
`bundles/<name>/files/{checks,scripts,knowledge,skills,claude-skills}/` copied into `_echo/`;
`claude-skills/` also goes to `.claude/skills/`. Bundle knowledge is area `*` or an area the bundle or its
includes declare. A bundle that delivers knowledge or skills includes `catalog`. `bundle validate` checks the
sources.

### PR

Through `python _echo/echo.py run pr`:

| Command | What |
|---|---|
| `start TASK [--branch B] [--base BASE]` | start `task/TASK` from the current dev branch or BASE (with `slots`: reserve a slot); a branch already on origin is continued |
| `open --title T [--body B] [--draft] [--base BASE]` | on a task branch: run `echo:pre-pr` checks, push, `gh pr create` into BASE (default: the base given to `start`, else the dev branch) with a hidden mark, run `echo:post-pr`; on an open PR only push |
| `verify NUMBER` | for whoever merges: the PR was opened by `open` (its mark matches its branch) |

A branch is pushed only by `open` (`pr_push_guard.py`, pre-push); the main and dev branches, tags and deletions pass.
Knowledge: tag `code` says to start with `pr start`, `pr` how to open a PR, `merge` to run `verify` first.
A project binds its own PR rules to `echo:pre-pr`; their output tells the agent what to fix.

### Slots

N prepared git worktrees next to the repo (`<repo>/../<repo-name>.slots/<n>`), N from `slots` in
`_echo/config.json` (set with `run slots count N`), else a line `echo-slots: N` in the root `CLAUDE.md` / `AGENTS.md` (default 3). `pr start` reserves a slot, `pr open` from a
slot frees it (`echo:post-pr`). Through `python _echo/echo.py run slots`:

| Command | What |
|---|---|
| `init` | create the missing slots |
| `status` | slots and who holds them |
| `reserve TASK --detach COMMIT` | borrow a free prepared slot at COMMIT without a branch (the tests' parallel runs) |
| `reserve TASK [--branch B] [--base BASE]` | take a free slot, start `task/TASK` from the current dev branch or BASE (a branch on origin is continued); fails when all are taken; `pr open` with ECHO_PR_KEEP_SLOT=1 keeps the slot |
| `release [--slot N] [--force]` | free a slot without a PR; the branch stays |
| `count [N]` | print the slot count, or set it in `_echo/config.json` |

Check: a commit inside a slot needs the slot reserved and on its branch (`slot_guard.py`, pre-commit).
Knowledge: tag `code` says to work only in the slot's folder.

### Tests

Every test is classified by tags, which are the test framework's own categories (C#: `[Category("exclusive")]`). A
test's speed is measured, never tagged: `fast`, `medium`, `slow`, `very-slow`, each a limit on one test's time
(1.5s, 5s, 15s, 150s; `tests.limits` in `_echo/config.json`). The speed is the first whose limit holds the median of
the test's last 5 load-adjusted times (seconds / the load's multiplier, 1 for older runs and adapters without a
load, of passed and too-slow runs in `runs.jsonl`); of an even count the lower middle one, so one outlier never
moves a test. A test without one is new, runs with the very-slow limit and that run gives its speed; until then it
selects as very-slow, except as one of the task's own tests (`--task`), so `--not very-slow` runs it only there; a
selection that leaves unmeasured tests out says how many, and `run tests run --unmeasured` measures them all once. A
speed tag in a source is ignored, `list` marks it and `lint` refuses it, so agents cannot move a test to a slower
speed. A passed test fails as `too-slow` only over the limit of the next slower speed, at most 4x its own (slow:
60s; headroom, as the tags had; very-slow and new tests: 150s; one such run can be noise: run again; if it stays,
make it faster); every run counts in the median, and when the median with this run puts it in a slower speed it
passes instead, moves there, and on a recorded run echo makes a draft task "make test ID faster" naming the commit
(bundle tasks; one while it is open, under an OS lock; when it cannot be made, the output says to add it by hand);
`check` lists the tests that moved on the branch. Speeds come from `runs.jsonl`, so they are local to the clone: two
machines can disagree, and a fresh clone starts with every test new (very-slow for selection; `run --unmeasured`).
`--tag fast`, `--not very-slow` and every pipeline step that selects by speed use the measured speed. The limit
grows with the load other work put on the machine while the test ran: too-slow only over limit x min(5, 1 / (1 -
u)), u the busier of CPU and disk (their busy share from psutil counters read in the test's process when it starts
and ends, its own CPU time left out; no polling; on Windows and macOS disk time counts IOs in flight, so it reads
high). A parallel run that keeps every core busy (jobs = cores) gets the cap by design, since the cores' counters
cannot see how many more wait. `tests.load_cap` changes the 5 (1: off). Only adapters that report a load per test
get scaled limits (tests-python does; tests-dotnet does not yet). The output names a test that passed only under
load and the tests run with bare limits, and why; `runs.jsonl` keeps each run's load and multiplier. A test too slow
on a quiet machine fails there; one that always runs under load is not caught yet. The bundle installs `psutil` at
install and upgrade (pip, user site); when pip fails or psutil is missing at a run, limits are unscaled and a record
goes to `problems`. Load tags, at most one level per resource: `cpu-`, `gpu-`, `disk-` `low|mid|high`; none means
low. `perf`: the test proves performance. `exclusive`: the test runs alone. A commit with an unclassified test (two
levels of one load) or a speed tag fails (pre-commit).

Through `python _echo/echo.py run tests`:

| Command | What |
|---|---|
| `list [SELECT] [--json] [--branch B]` | tests, measured speed and the median it comes from, tags, group, state on HEAD (`passed`, `failed`, `stale`, `never`, ...), number of runs, actuality on B (default: the dev branch) |
| `run [SELECT] [--force] [--budget S] [--fill] [--seed N] [--branch B]` | run the selected tests not yet passed on this code; the exclusive pass last (a whole group together when a member is exclusive); over the budget (seconds) the run is killed, exit code 3; `--fill`: the time the budget left is filled (below); `--seed N` repeats the filler's order; the run sets the actuality of B (default: the current branch) and says so |
| `merged BRANCH --into INTO [--conflicts]` | the merger says BRANCH was merged: INTO takes each test's highest actuality; into the dev branch, the tests not run in BRANCH lose 0.1 (0.2 with conflicts); run in the clone where BRANCH's tests ran; the same merge again changes nothing |
| `check [SELECT]` | exit 1 unless every selected test is classified and passed on this code |
| `lint [--staged]` | every test is classified and has no speed tag |

SELECT: `--tag T` (has all), `--not T` (has none), `--task` (tests in files the branch changed since its base,
the dev branch by default),
`--id ID` (only these). A run that would take over 30s on a clean tree borrows free prepared slots at the same
commit (`slots reserve --detach`), splits whole groups between them by their tests' last times and their groups' last
wall times, and gives them back after (`tests.parallel`, default 4, 0: off). Groups (the tests a framework prepares
together: a unittest class, an NUnit fixture) are never split: the adapter's `list` reports each test's `group`, and
without it each test is its own group; a group with an `exclusive` member runs in the exclusive pass, whole, after
the parts. After a run each measured group's cost is printed: its wall time and the sum of its tests' times, with the
ratio only when the tests took 0.5s or more (below that it is interpreter startup); the adapter reports the wall
time as `_groups` in its run report, no report: no numbers. `runs.jsonl` keeps a group record (adapter, group, wall,
sum, commit), so a group's last wall time weighs it in the next split, and `list --json` carries the group. Wall
times share the load of the run itself (its parallel parts included): compare them within one quiet run.
`list` shows the group. `echo:pre-pr` runs `check --task`: `pr open` refuses while the task's tests have not passed.
A project adds its own rules the same way, e.g. `trigger add echo:pre-pr scripts/tests.py check --not very-slow`.

Actuality says how recently a test ran on a branch: a number 0..1 per test and branch, kept in
`<git-common-dir>/echo-tests/actuality.json` next to the runs (local to the clone; disposable: without it every test
has 0). A recorded run that finished a test (passed, failed, too-slow, skipped) sets it to 1 on the current branch
and says so, as does a selected test not run again because it passed on this code; a test the budget killed,
uncommitted changes and a detached HEAD (without `--branch`) change nothing. Squash merges leave no ancestry, so
whoever merges calls `run tests merged BRANCH --into INTO`, in the clone where BRANCH's tests ran (another clone has
not seen them, and every test would decay): INTO takes the highest value of each test; only a merge into the dev
branch decays, every test not run in BRANCH (on it or on branches merged into it) losing 0.1, 0.2 with
`--conflicts`, floor 0. BRANCH then hands over its values and keeps only the mark of the merge and its tip, so the
same merge again (a retry) changes nothing.

`run --fill --budget S` fills the time the selected tests leave, on a clean tree after they passed within the budget
(else it says why it skipped): the lowest actuality on the dev branch first, then other tests of its group up to 50%
of the time left, then the next lowest outside that group, and so on (times: last run, else the limit); never
very-slow or unmeasured tests, nor what the run's `--not` (and `ECHO_TESTS_NOT`) excludes; never fewer than 3 (the
window grows for them). The filler runs shuffled, whole groups in random order (`--seed` repeats an order; adapters
run the ids in the order given where the framework allows: tests-python does, dotnet test cannot). Its outcomes
never change the exit code, and its records (key `filler` in `runs.jsonl`) prove nothing and fail nothing for
`check`: they give times and actuality (`list` counts them apart: `3 runs (2 filler)`). A failed or unreported
filler test gets a draft task `fix test ID`, one that failed in the shuffle but passed run alone right after a draft
`test ID leaks state` (with the order to repeat it through the adapter), each with the commit (bundle tasks; one
while it is open). Each outcome is a line: `filler failed|missing|order-dependent: ID at COMMIT; draft task #N:
TITLE` (` (already open)` when the draft was there), `; no draft task (WHY): add it by hand, ...` without one;
`filler too-slow: ID at COMMIT (...)`. A filler test the window kills is not recorded. Nothing in echo parses
these lines yet.

A test passed on this code when its latest run on a commit that differs from HEAD only in ignored files passed.
Ignored files: `_echo/tests-ignore.txt`, one glob per line; default `*.md` and `_echo/*`. Runs with other
uncommitted changes are not recorded. Runs are kept in `<git-common-dir>/echo-tests/runs.jsonl`: local to the
clone, shared by its worktrees and slots; group records (no `test` key: adapter, group, wall, sum) sit there too.

Languages come as adapters, `_echo/scripts/test-adapters/NAME.py` (`list` prints the tests with file, tags and group,
`run IDS REPORT` runs them and may add each group's wall time as `_groups`; contract in `run tests --help`). A
project can write its own. `tests-dotnet` reads
the C# sources and runs `dotnet build` + `dotnet test`; the target `.sln`/`.csproj` goes in
`_echo/tests-dotnet.txt` (default: the one in the repo root); a test's group is its fixture class. `tests-python`
reads the Python sources (tags: a decorator named `tags`, `@tags("exclusive")`) and runs each test class in its own
process, several at once; where to look and how goes in `_echo/tests-python.json` (`dirs`, `jobs`, `isolate`: `test`
for a process per test); a test's group is its class.

### Tasks

echo's own task system; tag `tasks` and its skill tell agents how to use it. Through `python _echo/echo.py run tasks`
(any read with `--json`):

| Command | What |
|---|---|
| `add TITLE --tier junior\|middle\|senior [--type T] [--label L] [--area A] [--dep ID] [--field K=V] [--body TEXT] [--backlog]` | make a draft task, print its id; refused without a tier or a direct `--field agent=A --field model=M` (a backlog item needs none) |
| `backlog TITLE [--body TEXT]` / `backlog close ID --by CHAIN` / `backlog reopen ID` / `list --backlog` | write into the backlog; close an item into the chain made from it (status `closed`); undo that; the items still lying there, newest first |
| `backlog adopt` | tasks labelled `backlog` before the backlog existed become items |
| `release ID` | the task and every draft it depends on go to `open`, the runner's pool; refused, moving none, while one of them has no model or the config has no tiers |
| `show ID` / `list [--status S] [--label L] [--type T] [--text X] [--ready]` | read; `--ready`: open, dependencies done |
| `move ID STATUS [--reason R]` | change the status; only allowed moves (`statuses` lists them) |
| `dep ID ON`, `label`, `area`, `field ID KEY VALUE`, `section ID NAME TEXT [--opens-at S]`, `edit` | change a task |
| `finding ID TEXT`, `log ID`, `export [FILE]`, `import FILE` | findings, history, JSONL |

A backlog item is a task labelled `backlog` (by `backlog`, `add --backlog`, `add --label backlog` or `label`: one rule):
no chain, no dependencies and nothing depending on it, no test wishes, no model. The runner never takes it and
`release` and `move ID open` refuse it; it lies there until someone sorts it out. plan-tasks takes backlog items as its
spec and closes each with `backlog close ID --by CHAIN` (status `closed`, field `closed_by`; the chain is a task that is
not an item and not dropped), or an item is dropped with a reason. A chain dropped later leaves its items closed: `backlog reopen ID` (`list --backlog --status closed` shows `(dropped)`). `import FILE` writes what the export holds; an old labelled task with dependencies comes in as it was and `backlog adopt` fixes it. What goes into the backlog and what is a finding is
in the tasks knowledge.

No epics: a chain of tasks ends with a task that depends on the rest. Statuses `draft`, `open`, `work`, `repeat`,
`blocked`, `done`, `dropped`, `closed` (a backlog item that went into a chain);
other bundles add theirs in `_echo/scripts/tasks.d/<name>.json`. A section with `--opens-at` shows once the task
reached that status. The database is `_echo/tasks/tasks.db` in the main checkout, not committed; slots use it too.
With `ECHO_TASK_SCOPE=ID` a caller sees and changes only task ID and the tasks it made (plus reads their
dependencies). Triggers: `echo:task-created`, `echo:task-changed`, `echo:finding-added`, `echo:task-pre-move`
(a failure refuses the move), `echo:task-moved`; scripts get `ECHO_TASK_ID` and, for moves, `ECHO_TASK_FROM`,
`ECHO_TASK_TO`.

Model tiers: `tiers` in `_echo/config.json` defines the agent and model of `junior`, `middle` and `senior`, all three
(`{"tiers": {"junior": {"agent": "claude", "model": "haiku"}, "middle": {...}, "senior": {...}}}`); a project without
them gets a clear error. A task made for an agent has a tier (the field `tier`) or a direct `agent` and `model`;
`run tasks add`, `run tasks release` and `mattflow plan` refuse otherwise, and the runner resolves the tier when it
starts the task; it does not start without the three tiers, and a task with no model waits in `open` with a problem
(source `runner:model`). The three tiers are always required; a direct pair is a per-task override, so `release`
refuses a chain whose project has no tiers too. The agent and the model come together from one place, the tier or the
task's own pair, never mixed. A fallback names its own agent and model, `agent:model`. Tasks made before tiers
existed: `run tasks tier-missing middle` gives a tier to the ones without a model, rewrites a fallback that named an
agent alone with the model it inherited, and lists what still needs a person. A task type whose `prepare` names the
model (`own_model` in `tasks.d`: compress and the matt-flow tests types) needs none; the make-it-faster task has tier
`middle`, an owner check has its work's tier but at least `middle`, and the chain-end task has the plan's `tier`
(default `senior`), never below any of its tasks.

### Matt's workflow

`matt-flow` adds tag `plan`: grilling, domain-modeling, to-spec and `plan-tasks` lead from an idea to a spec and
then to a chain of draft tasks (`python _echo/echo.py run mattflow plan FILE.json`). `plan-tasks` first derives the
unit of work (one result, one check, its reach) and shows it, merges before it splits, lets same-code-path tasks merge,
puts `after` only between tasks on the same functions, gives each task a tier and makes nothing before the user's yes;
the plan file needs `unit` and a `tier` (or `agent` and `model`) per task, and may name the chain-end's `tier` (default
senior, never below its tasks); the unit is written into each work task, where
its agent and its owner check read it. Released and run by the runner: each `work` task in its own slot on `task/<id>` from `chain/<name>`; after hand-in the test wishes, then
uncommitted changes go back to the agent. Agents never run tests (they build and lint): a `tests` task after each
work task runs the work's tests (every speed, 5 minutes in all), then the project's tests but slow and very-slow
(measured) (5 minutes; over it the agent picks the tests that matter, `run mattflow pick`, and those run within 3
minutes from then on; `mattflow.budget`, `budget_pick`); red goes back to the same agent session and the task runs
again (99 rounds: blocked); green puts the costs of the work's own test groups into the work task as the section
`group cost` (a note, not red) and opens a PR into the chain's branch (5 refused PRs: blocked); an `owner-check` task
(cache TTL 5m) reads the work and may send it back with notes up to 3 rounds (the tests run again), then merges the
PR; the last task (`chain-end`, after every owner check) makes the chain work together; after it hands in the
chain's tests (`--task` against the dev branch), fast and medium only, run within 10 minutes (`mattflow.budget_end`;
over it: back to the agent to make them faster; red: back to it), then the filler fills the time left (its
failures become draft tasks labelled `chain:<name>`, never blocking), then a PR brings `chain/<name>` to the dev
branch. Slow tests do not run in a chain (they run at release); chains planned with a `tests-slow` task still run
it. Findings of the chain reach the next tasks through a cheap model (the tier junior,
or `findings_agent` and `findings_model` together in the `mattflow` settings of `_echo/config.json`).

### Runner

One runner per project runs the task graph: `python _echo/echo.py run runner start [--threads 8] [--detach]`,
`stop`, `status [--json]`, `log [--task ID]`. It takes `open` tasks whose dependencies are done, calls the task
type's `prepare` script, starts the agent (task fields `tier`, `agent`, `model`, `effort`, `fallback`; there is no default model: a task with none waits open with a problem), and after the
session calls `finish` and looks at the status. No timeouts; all its state is in the tasks database, so a restart
continues the same sessions. A task moved to `dropped` stops its agent. An agent whose chat has not grown for 30
min (no command running), or whose one command runs over 4 h, is stopped and its session continued; twice in a
row: `blocked`. `status --json` is for outside software: alive or not, the runs with their session ids and chat
files. Events are kept 30 days. Claude's prompt-cache TTL per session: `prepare`'s `ttl`, the task field `ttl`, or
`runner.ttl` (default `1h`; `5m` for one-prompt tasks); a session resumed after its TTL ran out is recorded as a
problem. Settings: `runner` in `_echo/config.json`; details in `run runner --help`.

### Studio

One page for every runner on the machine: `python _echo/echo.py run studio open`, or
http://echo.localhost:4747 (http://echo.localhost too where port 80 is free). Nothing to install by hand: a runner
that starts makes sure Studio runs and is not older than its project's, and installs it into the user's folder
with autostart at logon (Windows `HKCU\...\Run`, Linux a systemd user unit or `crontab @reboot`, macOS a
LaunchAgent). Runners beat to it every 10 s; the page lists them all, running or not, shows a project's runs in
work and last events; its tasks as a filtered table and as a dependency graph, the backlog as a list of its own (newest first, closed items with their chain), each task's card with sections,
fields, findings and log; open problems of the project in red on top; and starts, stops or forgets a runner. It listens on 127.0.0.1 only and
refuses other sites' pages. `ECHO_STUDIO=0` keeps runners away from it; details in `run studio --help`.

### Compress

`compress` (includes `catalog` and `runner`): a cheap model rewrites a text as telegraphic fragments
(`prompts/compress.md`) in a runner task; the caller says what to do with the result.
`python _echo/echo.py run compress add TEXT [--then '["set", "billing", "{text}"]' ...]` runs the echo commands
with `{text}` = the compressed text (it is also the task's `result`). First user, hint review:
`run compress hint ID --area A [--tag T] [--text TEXT]` compresses the area's text plus the hint (or TEXT, any
language), `set`s it and resolves the hint; the skill `echo-hints` uses it. Every `set` also makes a `keys` task
that writes the text's search keys. Model: the tier `junior`; `compress` in `_echo/config.json` may name its own `agent` and `model`
(both), and `effort`.

## Layout of `_echo/`

| Path | What |
|---|---|
| `areas/NAME.json`, `tags/NAME.json` | one file per area or tag: `{"description": ...}`, `{"removed": true}` |
| `knowledge/AREA/TAG.md` | catalog: one file per text (below); `_common.md` = the area's common text, `_all/` = area `*`; other `.md` files (`--file`, bundles) too |
| `base.json` | catalog: built from knowledge, rebuilt automatically, not committed |
| `hints/*.json` | catalog: hints and requests from agents |
| `history/` | journal of every change, request and decision, one file per event |
| `hits/BRANCH.jsonl` | catalog: usage log of `prompt` and `search` (for `stats`), one file per branch |
| `search/AREA/TAG.json` | catalog: search keys of a text |
| `triggers.txt` | trigger bindings |
| `skills/`, `bindings/` | catalog: skills; their bindings to areas and tags, one file per binding |
| `claude-skills/` | skills bundles place in `.claude/skills/` |
| `checks/`, `scripts/` | check scripts and tools (`run NAME` runs `scripts/NAME.py`) |
| `bundles/`, `bundles.json` | bundle sources; what installed bundles delivered, area mappings |
| `migrate-ignore.txt` | globs `migrate` skips |
| `tests-ignore.txt`, `tests-dotnet.txt`, `tests-python.json` | `tests` bundle: changes that do not need a rerun; the .NET test target; the Python settings |
| `analysis.json`, `analysis/profiles/` | `agentic-code-analysis`: what to analyse, with which models; project profiles |
| `VERSION`, `migrations/`, `migrated` | installed echo version, its migrations, the version the project migrated to |

Knowledge file format:

```
server.net                  <- first line: the area (full dotted path), or * for any area
Relay networking.           <- text before any header: the area's common text (not for *)
## tests                    <- header: a tag
Use EditMode tests.         <- text of the tag in this area; common + tag <= 200 lines
```

English only: cyrillic is rejected in knowledge and dictionaries. Hints may be in any language.

## Commands

Catalog commands (`prompt` to `skill`) are aliases of `run catalog ...`; without the catalog they say to
install it.

| Command | What |
|---|---|
| `prompt [--area A ..] [--tag T ..] [--no-count]` | print the knowledge for the task |
| `search WORD [WORD] [--no-count]` | the knowledge matching one or two words, from every area and tag, best first |
| `keys [--all] [--backend B --model M] [--parallel N]` | write search keys for changed knowledge with a cheap model (`agents` bundle) |
| `validate [files]`, `build` | check knowledge files, rebuild the base |
| `index` | print the index of tags and areas, add the links to `CLAUDE.md` / `AGENTS.md` |
| `layout` | move the old shared files of `_echo/` into files of their own; after a merge, resolve the conflicts they give |
| `migrate` | list what the project must change; exit 1 if anything |
| `version` | installed echo version and the version the project migrated to |
| `new-version [--bump B] [--dry-run] [--resume V]` | the project's next version; on the staging branch make it (see Versions) |
| `migrations [done]` | print the pending echo migrations (exit 1 if any); `done` marks them applied |
| `new AREA [--tag T ..] [--file NAME.md]` | create `knowledge/AREA/TAG.md` per tag (or NAME.md with them all) |
| `set AREA [--tag T] TEXT [--ref ID] [--file NAME.md]` | replace a common/tag text in its own file (or NAME.md); AREA `*` = any area |
| `unset AREA --tag T [--ref ID] [--file NAME.md]` | remove a tag text |
| `area\|tag add NAME DESC`, `area\|tag describe NAME DESC`, `area\|tag remove NAME` | core: dictionaries; with the catalog remove also deletes its knowledge |
| `hint add [--area A] [--tag T] [--sha SHA] TEXT` | agent: leave a hint |
| `request area\|tag NAME REASON [--sha SHA]` | agent: ask for a new area/tag |
| `hint list [--all]`, `hint resolve ID applied\|rejected COMMENT` | review |
| `stats [--low N]` | hits per section, lowest first; requested sections with no text; searches, searches that found nothing, sections no search found |
| `skill add PATH`, `skill remove NAME`, `skill bind\|unbind NAME [--area A] [--tag T]`, `skill list` | catalog skills |
| `trigger add\|remove TRIGGER SCRIPT [ARG ..]`, `trigger list\|install`, `trigger run TRIGGER [-- ARG ..]` | triggers |
| `bundle list\|validate`, `bundle install NAME [--area FROM=TO ..]`, `bundle remove NAME`, `bundle upgrade [NAME ..]` (`--keep`/`--take`) | bundles |
| `run NAME [ARG ..]` | run `_echo/scripts/NAME.py` |
| `install REPO [--private] [--bundle NAME ..] [--area FROM=TO ..]` | install into a repo |
| `local` | private mode: write this worktree's `CLAUDE.local.md` and the bundles' `.claude/skills/` |

Nothing is deleted for real: removed knowledge and every decision stay in `history/`.

## Workflow

With the catalog:

1. Agent starts a task → runs `python _echo/echo.py index` (linked from `CLAUDE.md` / `AGENTS.md`) → `prompt` with the
   task's tags and areas.
2. During the task it learns a rule or trap → `hint add`; misses an area/tag → `request`.
   A hint stores HEAD and the list of uncommitted files, so the reviewer can find the work behind it.
3. Commits run the project's checks; a failed check blocks the commit with its message.
4. You say "review the hints" ("разбери хинты") → skill `echo-hints`: one record at a time, the agent checks
   it against the code and proposes a `set` / `area add` / `tag add` or a rejection; you decide.
5. `stats` shows which knowledge nobody asks for and what is asked for but missing.

Agents change knowledge only with your direct consent; this is enforced by the skills' text, not by the tool.

## Developing echo

Echo is installed into this repo itself (`_echo/`, bundles `core`, `catalog`, `pr` and more); agents run `python _echo/echo.py index`
like in any project. Its own rules:

- `checks/echo_source.py` (pre-commit): `VERSION` and `migrations/` are valid; the copy in `_echo/` matches the
  source (else `python echo.py install .`); installed bundles are at the source versions.
- `checks/echo_pr.py` (`echo:pre-pr`): a PR that changes `echo.py`, `echo_lib/` or `bundles/` adds
  `migrations/unreleased/<name>.md` (first line `bump: patch|minor|major`, then steps); a changed bundle has a
  new version; released migrations and `VERSION` change only on release.
- Versions: `versioning` is semver, its bump `scripts/release.py bump` (the biggest bump of `unreleased/`).
  `python _echo/echo.py new-version` on main (or `run release`: on main only, pull, then the same) makes the
  version from the tags. `scripts/release.py new-version` (`echo:new-version`) moves `unreleased/` to
  `migrations/<version>/`, writes that version to `VERSION` (an output: the tags are the base, so a dev branch with an
  older `VERSION` releases fine), refreshes `_echo/`, commits and moves the tag onto that commit; the core pushes
  main and the tag; `scripts/release.py publish` (`echo:version-published`) makes the GitHub release, its notes the
  version's migrations by bump, without file names. Each step skips what is done.

Tests: `python -m tests` runs the suite in parallel (`python -m unittest` still works, one test at a time).
