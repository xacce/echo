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

- one line in `CLAUDE.md` and `AGENTS.md` for an agent without a hook: run `python _echo/echo.py index` if the index
  is not in its context (files are created if missing);
- agent hooks in `.claude/settings.json` (Claude Code) and, where the project has `.codex/`, `.codex/hooks.json`
  (Codex) that put the index into the agent's context themselves (see [Index](#index-what-agents-read-first)); your own hooks and settings there stay;
- `.claude/skills/echo/` and `.claude/skills/echo-hints/` — skills for Claude Code agents;
- `_echo/base.json` (the built base) in your `.gitignore`.

Your data (areas, tags, knowledge, hints, history, checks) is kept on every install. A project that already
has `_echo/index.md` from an echo before the catalog bundle gets the catalog installed by `install`, with all
its knowledge.

Commit everything under `_echo/`, `.claude/skills/echo*`, `.claude/settings.json`, `.codex/hooks.json`,
`CLAUDE.md`, `AGENTS.md` to your repo. Codex runs a project's hooks once a person trusts them (`/hooks` in Codex).
`install` names a hook file it skipped and why (no `.codex/`, a file the team tracks in private mode).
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
  `CLAUDE.md` / `AGENTS.md` carry no link, so neither the team's agents nor Codex see echo. The agent hooks go to
  `.claude/settings.local.json` and `.codex/hooks.json` (not when the team tracks it), ignored the same way.
- On top of a shared install, `--private` removes the link from `CLAUDE.md` / `AGENTS.md` and echo's hooks from
  `.claude/settings.json` / `.codex/hooks.json` (an emptied file is deleted) and untracks `.claude/skills/echo*`;
  commit that.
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
python _echo/echo.py set '*' "Ask before deleting files."                        # common text for any area: every prompt serves it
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

An agent can skip that line (after a compaction, or for a new task in the same session), so the catalog also
installs an agent hook and the tool, not the agent, brings the index. Claude Code (`.claude/settings.json`) and
Codex (`.codex/hooks.json`, only where the project has `.codex/`): on session start, resume, clear and compaction
`echo.py hook session` prints the index into the context. The hook is one `python -c` line that finds
`_echo/echo.py` from `CLAUDE_PROJECT_DIR` or any folder below the root; it never fails: no echo (a branch without
it) or any error is silence and exit 0, never a blocked prompt.

Runs that echo starts itself (the `agents` bundle) say what they are in `ECHO_AGENT_JOB`: `tool` for a helper call
(compress, `"tools": false`, one-shot calls), when the hook prints nothing; `task` for a runner task session, which
gets the index like a person's session, but not again when the runner resumes it for a
repeat message (its transcript has it; after a compaction it comes again). A script of yours that calls an agent as a helper sets
`ECHO_AGENT_JOB=tool` too. A new `task` on codex or opencode gets the index on top of its prompt
(`ECHO_AGENT_INDEX=prompt` keeps Codex's start hook from printing it twice): Codex runs untrusted project hooks
not at all, and opencode has no command hooks, so an opencode session gets the index only at its start, not after a
compaction. When the index cannot be made, the job's log says why and the task runs without it.

`bundle upgrade` puts missing hooks back, even with `--keep`, like the links: echo's hook leaves only through
`bundle remove catalog`, which takes only echo's out; echo's hook is known by its
event and command, so a matcher you changed stays yours. The files keep their indent, line ends and BOM. A hook file that is
not valid JSON stops a bundle operation before it changes anything; a checkout (`local`) skips it and says so.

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
reported with the `git push` that creates it), and `branches` takes only `dev` and `staging`. A version is made on
the staging branch (see Versions); the release task (matt-flow) brings dev into staging; `run release` by hand
publishes the staging branch as it is. Plain pushes (the
pre-push check) are allowed to main and the dev branch, not to a staging branch other than main.

## Versions

A project's versions are the core's: `versioning` in `_echo/config.json`, `{"scheme": S, "bump": "SCRIPT [ARG ..]"}`.

- `semver` (default): X.Y.Z. The bump (`patch|minor|major`) comes from the caller (`--bump`), else from the bump
  script: a `.py` inside `_echo/` that prints the bump, or nothing when there is nothing to release.
- `calver`: `YYYY.MM.DD.N`, N counts the versions of the day from 1.
- `counter`: 1, 2, 3 ...

A version is the tag `v<version>`; the last one is the highest tag of the scheme reachable from HEAD (a tag on a
side branch does not count).

```
python _echo/echo.py version next [--bump B]   # print the next version
python _echo/echo.py version make [--bump B]   # on the staging branch: make it
```

Nothing to release (the bump script printed nothing): exit code 3, apart from a failure (1). `make`:

1. Refuses, touching nothing, off the staging branch, with uncommitted changes, when HEAD already has a version,
   and (with an origin) when the staging branch is behind origin's after `git fetch --tags`.
2. Fires `echo:new-version VERSION BASE` (BASE: HEAD now): subscribers prepare the version (a version file, a
   changelog) and may commit on top, any number of them; what they write they commit. A failure, or uncommitted
   changes or new files left: nothing is tagged or pushed, and the message gives the exact commands that drop what
   they left (`git reset --hard BASE && git clean -fd -- PATHS`); after them `make` can run again.
3. Tags the resulting HEAD `v<version>` and pushes the staging branch and the tag to origin. A failed push: the
   message gives the push and publish commands to run by hand. Refused as non-fast-forward (another clone pushed
   staging after the fetch): the version cannot go there; the message says how to drop it (`git tag -d`, reset to
   BASE, pull) and make it again.
4. Fires `echo:version-published VERSION COMMIT` (the tagged commit, on origin by now): subscribers publish (a
   GitHub release, a package). A failure: the message gives the command that reruns them,
   `python _echo/echo.py trigger run echo:version-published -- VERSION COMMIT`.

`make` pushes with the environment it was started with: run it as the account that may push to staging.

## Status

`python _echo/echo.py status` (`--json`: the same data; `-v`: the units' links) shows three blocks: the units in
work (a card each, from the bundles' reporters), the branches done and not in dev (local and origin's with commits
dev lacks, by git alone), and dev's commits since the last version tag, with the next version and the unreleased
migrations; then problems. Branch names come from `branches` in _echo/config.json. Bundles report units through
scripts bound to `echo:status`: the `tasks` bundle gives every chain in flight (its step, what runs, what waits) and,
when no workflow's reporter has it, a release; the `matt-flow` bundle lists the chains merged into dev and not yet
in staging and the release task; the `tests` bundle the tests' actuality at the dev and staging heads and what holds
the release. The contract for a reporter: [docs/design/status.md](docs/design/status.md). Studio's Pipeline tab
draws this JSON in its three blocks and gathers (and words) nothing of its own (docs/design/studio.md).

## Triggers and checks

`_echo/triggers.txt` binds scripts to triggers, one per line: `TRIGGER SCRIPT [ARG ...]` (shell-quoted), the
script path relative to `_echo/`. Triggers are git hooks (`git:pre-commit`, `git:commit-msg`, ...) and echo
events run by echo scripts: `echo:pre-pr` (before `pr open` pushes; a failure stops it), `echo:post-pr`
(after the PR is opened), `echo:dictionary-changed` (an area or tag was added, described or removed; args
`KIND ACTION NAME [--ref=ID]`), `echo:bundles-changed` (after a bundle install, upgrade or remove, and after git
brought other bundles, see below) and
`echo:knowledge-changed` (the catalog's `set`; args `AREA TAG PATH REF`, TAG and REF may be empty) and
`echo:new-version` and `echo:version-published` (`version make`; args `VERSION COMMIT`, see Versions) and
`echo:merged-dev` (matt-flow's merge-dev task merged a chain into the dev branch; args `CHAIN COMMIT`, COMMIT: the
PR's merge commit, or the dev branch's head when gh cannot name it) and `echo:status` (`status`: each script prints
a JSON report of a stage, see Status).

`echo:bundles-changed` fires once whenever the bundle state of HEAD (`_echo/bundles.json` and `_echo/bundles/`)
differs from the last one this worktree saw (kept in `git rev-parse --git-path echo-bundles-seen`). echo's own
`post-merge`, `post-checkout` and `post-commit` stubs (written whether bound or not) compare it in shell, so with the
same state they start no Python; every echo command (but `trigger`; `trigger check` runs it alone) runs the same
check first, for what runs no hook: `reset --hard`, a fresh clone, a project whose `core.hooksPath` holds the team's
tracked hooks (echo writes its own stubs there only for a hook a trigger binds). The agent's hook never waits for
the scripts: it starts `trigger check` detached and says nothing. A pull, merge, squash merge, rebase, branch
checkout or commit that leaves HEAD with other bundles fires it; so does the first check in a worktree that has no
state yet, which makes that first command wait for the scripts. Its scripts must be idempotent: committing a bundle
change made by `bundle install|upgrade|remove` fires it again. The state is written only once every script passed: a
failure (a `triggers.txt` that cannot be read too) is printed (never failing git or the command) and fires again on
the next check. A lock file next to the state keeps a second check from starting the scripts while one runs.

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
| `catalog` | knowledge by area and tag in place of `CLAUDE.md`: index, `prompt`, hints, stats, catalog skills, skills `echo` / `echo-hints`; agent hooks that print the index (Claude Code, Codex); knowledge `echo-failure.md`, served with every `prompt` (an echo failure is a defect of echo for every consumer: problems, cause in echo, design agreed with the owner, a local patch only unblocks); check: links, layout of `_echo/`, knowledge, no nested CLAUDE.md / AGENTS.md |
| `pr` | (+core, catalog) tags `pr`, `merge`; tasks run on a branch and end with a PR opened by `run pr open` |
| `slots` | (+pr) tasks work in reserved worktree slots; a PR frees the slot; slot tags (`run slots tags TAG 1-10,12`): a slot carries any number; Work is the tasks', ARC the ARC system's |
| `file-limits` | check: a staged source file has at most 800 lines |
| `unity-limits` | (+file-limits) check: a touched Unity assembly (.asmdef) has at most 10000 lines |
| `dotnet-limits` | (+file-limits) check: a touched .csproj has at most 10000 lines |
| `rust-limits` | (+file-limits) check: a touched crate has at most 10000 lines in `src/` |
| `tests` | (+pr) tag `tests`; a test's speed is measured from its runs (never tagged), load tags, limits scale with the machine's load (psutil), passed runs are not repeated, a PR needs its task's tests passed |
| `tests-dotnet` | (+tests) .NET tests (NUnit, xUnit, MSTest) from C# sources, run with `dotnet test` |
| `tests-python` | (+tests) Python unittest tests from the sources, `@tags(...)`, a class per process (its group) |
| `agents` | `run agents call|batch`: claude, codex, opencode (or a project script) agents by model and effort, alone or in parallel; session ids and resume for every backend; `ECHO_AGENT_JOB` (`task` or `tool`) for the agent's hooks; codex and opencode found outside PATH on Windows |
| `agentic-code-analysis` | (+agents) `run analysis`: profiles (prompt + JSONL schema); scripts split code into units, agents report, a script validates and merges |
| `analysis-gate` | (+agentic-code-analysis, pr) `pr open` refuses while a blocking problem sits on a line the PR changed |
| `tasks` | (+core, catalog) area `tasks`; `run tasks`: tasks with dependencies, fields, sections, extensible statuses, findings, triggers; reports every chain in flight into `echo status` (the step, what runs, what waits; the merge into dev and its phases under `dev`, a release under `staging`; a workflow's type words and stages come from its `tasks.d`) |
| `runner` | (+tasks, agents, studio, problems) `run runner`: one runner per project runs ready tasks with agents, in parallel, for as long as they take; keeps the bundles' services (`scripts/services.d`) running beside it; its current runs, waits and waiting reasons feed `echo status` (`runner_lib/live.py`, an optional read-only snapshot) |
| `studio` | `run studio`: one local page per machine (http://echo.localhost:4747) with every runner that ever started, alive or not; a project's pipeline (its `echo status --json` in its three blocks), tasks with filters and its task graph; start and stop runners from it. Runners install and update it; autostart at logon, no admin rights |
| `matt-flow` | (+tasks, slots, mattpocock-skills, catalog, problems) area `tasks.plan`: a spec becomes a chain of tasks (`run mattflow plan`); each is worked in a slot, gets its test wishes, an owner check, its tests run as a task and the work gets one answer (the check's notes and the failures), else a PR into the chain's branch. The chain starts from the dev branch and ends with a hand-in: its fast and medium tests, the filler, a PR into it |
| `tests-repair` | (+matt-flow, tests) a `tests-repair` task, started by a person, takes the perma red tests no chain works on, one work task per test file with those tests bound to it, and releases that chain |
| `arc` | (+tasks, slots, tests, runner) ARC, auto revert check: `run arc request --commit C --id ID ...` queues tests to run at a commit; the ARC system (a runner service) runs them on the slots tagged ARC and says per test passed or failed. Task type `arc`: queues its tests, waits, then calls the script its task names (`callback`) with the results. matt-flow uses it: other tests that fail in a tests step run where the work started; passed there: back to the work, failed there too: perma red |
| `problems` | (+catalog) area `problems`: `run problems add|list|close|send`: red flags any script records (a session resumed past its cache TTL); Studio shows the open ones on its Problems tab. `add --echo` marks a failure of echo itself (Studio shows "echo's"); every agent is told to record those; `send` previews one report per problem (project name, echo versions, text, task; own folders and tokens redacted, other paths and the project name go as they are) with its ids for echo's repository (`_echo/config.json` `problems.echo_repo`, default this one), and opens them with gh only with `--yes IDS`, the ids the owner read, from the owner's terminal (an agent needs `ECHO_OWNER=1`, set only when the owner said so); a sent record is never sent twice, a known issue gets a comment. The bundle's `link` tells every agent to record echo's failures |
| `mattpocock-skills` | (+catalog) [Matt Pocock's skills](https://github.com/mattpocock/skills) (grilling, spec, tickets, TDD, code review, ...) as catalog skills, not bound |

Bundle source: `bundles/<name>/bundle.json` (`name`, `version`, `description`, `includes`, `tags`, `areas`,
`triggers`, `skills`: `[NAME, AREA, TAG]` bindings, `link`: a line for `CLAUDE.md` / `AGENTS.md`, `hooks`:
`[EVENT, MATCHER, ARGS]` agent hooks for `.claude/settings.json` and `.codex/hooks.json`, ARGS = `echo.py`'s
arguments, `generated`:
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

A branch is pushed only by `open` (`pr_push_guard.py`, pre-push); the main branch, tags and deletions pass.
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
| `list [SELECT] [--json] [--branch B]` | tests, measured speed and the median it comes from, group, tags, state on HEAD (`passed`, `failed`, `stale`, `never`, ...), number of runs, actuality on branch B (default: the dev branch) |
| `groups [SELECT] [--all]` | the last cost of the selected tests' groups (the costliest; `--all`: every one) |
| `run [SELECT] [--force] [--budget S] [--fill]` | run the selected tests not yet passed on this code; exclusive ones alone, one by one, last; over the budget (seconds) the run is killed, exit code 3; `--fill`: the time the budget has left goes to the filler |
| `merged BRANCH --into B [--conflicts] [--no-decay]` | BRANCH was merged into B: B takes each test's higher actuality; into the dev branch, every test that did not run on BRANCH then loses 0.1 (0.2 with conflicts; `--no-decay`: nothing, for a run on a side branch that merged no code) |
| `check [SELECT]` | exit 1 unless every selected test is classified and passed on this code |
| `lint [--staged]` | every test is classified and has no speed tag |
| `adapter check NAME` | the adapter answers its contract: `list` prints JSON with an id and a file per test, the ids unique, `run` of one test writes its report; what is wrong is printed and the exit code is 1 |
| `owners [--task N] [--chain C] [--area A] [--json]` | each test's owner from the catalog in git: the task that added it, its chain and areas, or `base`; nothing is listed or run |
| `owners base` | every listed test in no catalog file goes into `base.json` (no owner): once on the dev branch when the catalog ships, then commit it |
| `owners record --task N [--chain C] [--area A ...]` | the listed tests in no catalog file and in a file the branch changed since its base (`ECHO_PR_BASE`) are task N's: added to its file and committed on the current branch (only that file); other ids in no file stay unowned and are named; a workflow runs it at hand-in |

SELECT: `--tag T` (has all), `--not T` (has none), `--task` (the tests its chain owns in the owner
catalog: of every catalog file the branch brought since it left the dev branch, plus its new tests not recorded yet,
what `owners record` would take; a test it only edited that another task owns is not its own; without
`_echo/tests/owners/base.json` it is the tests in the files the branch changed and says so on stderr),
`--id ID` (only these). A run that would take over 30s on a clean tree borrows free prepared slots at the same
commit (`slots reserve --detach`), splits the tests between them by their last times and gives them back after
(`tests.parallel`, default 4, 0: off). The split is by groups: tests that share their preparation (a unittest class,
a .NET fixture; the adapter reports it, without one a test is its own group) go whole to one part, never divided
(an `exclusive` test runs alone). After a run the costliest groups are printed with their cost: wall time against
the sum of their tests' times and, where the adapter reports it, the setup of the group (what its fixtures take once
for all its tests); only a group whose tests all passed has a cost. Costs come from the Python adapter only for now;
`tests-dotnet` reports groups (a fixture class; the classes of an xUnit `[Collection]` are one) but no times. Write a
new test into an existing group with the same preparation, and let tests clean up after themselves.
`echo:pre-pr` runs `check --task`: `pr open` refuses while the task's tests have not passed. A project adds its
own rules the same way, e.g. `trigger add echo:pre-pr scripts/tests.py check --not very-slow`.

A test passed on this code when its latest run on a commit that differs from HEAD only in ignored files passed.
Ignored files: `_echo/tests-ignore.txt`, one glob per line; default `*.md` and `_echo/*`. Runs with other
uncommitted changes are not recorded. Runs are kept in `<git-common-dir>/echo-tests/runs.jsonl`: local to the
clone, shared by its worktrees and slots.

Every test has an actuality per branch, 0..1, kept in `actuality.json` next to the runs: local to the clone like
them, so another clone (a colleague's, CI) has its own actuality and decay. A recorded run that finished a test
(passed, failed or too-slow) sets it to 1 on the current branch; a test killed by the budget, a run with uncommitted
changes and a detached HEAD change nothing. Whoever merges a branch calls `merged BRANCH --into B` (a squash merge
leaves no ancestry to read it from): each test that ran on BRANCH since its last merge is at the higher of the two
on B, and when B is the dev branch every other test then loses 0.1 (0.2 with `--conflicts`), floor 0, so a test no
pipeline runs sinks by 0.1 a merge. Merges into other branches never decay; they hand the branch's runs on (a task's
runs count for its chain's merge), except a merge out of the dev or staging branch, which only brings a branch up to
date. After the merge BRANCH's record is dropped (dev and staging keep theirs), so its old values never come back
and a reused branch name starts at 0. A BRANCH that is neither a branch nor in the file is refused (a typo).

The filler (`run --budget S --fill`; then the budget bounds the selected tests and the filler may run past it)
spends what the budget has left after the selected tests on the tests nobody ran for longest: the lowest actuality
on the dev branch first, then other tests of its group (their preparation is paid already) up to half of the time
left, then the next lowest outside that group, while the time lasts (a test's time: its last, else its speed's
limit). At least 3 tests always run: the window grows for them. Never very-slow or unmeasured tests. The picks run
shuffled (adapters run ids in the order given where the framework can and say so in their report: tests-python
does, dotnet test does not) and are recorded like any run; killed by the window a test is not recorded and keeps
its actuality. A failed or too-slow one runs again alone and that result is recorded, so a moment of load in the
shuffled window is not what counts: a too-slow the window left no time to confirm alone is not recorded either. A
failure stays a failure; failed and then passed alone is order-dependent, or flaky where the adapter ignores the
order (.NET). Filler outcomes never change the exit code: the section starting with `filler at COMMIT:` lists the
`failed`, `order-dependent`, `flaky` and `too-slow` ones for the caller to make draft tasks with the commit.

Owners: a test's owner is the task that added it, kept in git in `_echo/tests/owners/`: a file per task,
`TASK.json` (`task`, `chain`, `areas`, `tests`), so tasks in parallel never write the same file and never conflict,
and `base.json`, the tests there before the catalog, with no owner. At hand-in, before the tests, the workflow
(matt-flow) runs `owners record` on the task's branch: every listed test in no catalog file and in a file the branch
changed since the chain's branch is new and goes into the task's file with its chain and areas, which echo commits
there, not the agent; the file travels with the branch into dev like any change. Any other id in no catalog file (a
record that failed, a branch from before the catalog) is not the task's: it stays unowned and is named, in the work's
section `owners`, until `owners base` takes it. A renamed test is a new id. Nothing is read from test code: an adapter
only lists an id and its file. Without `base.json` `record` refuses (every test would be new) and matt-flow writes the
work's section `owners`, never red; so it does with a tests bundle older than 18.

Languages come as adapters, `_echo/scripts/test-adapters/NAME.py` (`list` prints the tests with file, tags and optional
group, `run IDS REPORT` runs them and may report each group's wall time and setup; contract in `run tests --help`).
Only a bundle writes there: a file no bundle delivered is refused by name, so a project's own adapter is moved out,
never copied (without the bundle record echo cannot tell). A project writes its own outside `_echo`, in
`echo-adapters/NAME.py` (`tests.adapters` in `_echo/config.json` changes the folder, never to a place inside `_echo`;
install and upgrade never touch it; a `_`-prefixed file there is a helper the adapter imports, not an adapter). A name
belongs to echo — pick another and your ids (`NAME:ID`) change with it, so the journal and the proof start over (an own
`pytest` beside the installed `python` runs every test twice). `run tests adapter check NAME` runs the adapter's `list`
and one `run` (bounded: 15s and the very-slow limit plus a minute; each call's process tree is killed at its bound) and
says what breaks the contract. `tests-dotnet` reads the C# sources and runs `dotnet build` + `dotnet test`; the target
`.sln`/`.csproj` goes in `_echo/tests-dotnet.txt` (default: the one in the repo root). `tests-python` reads the Python
sources (tags: a decorator named `tags`, `@tags("exclusive")`) and runs each test class in its own process, several at
once; where to look and how goes in `_echo/tests-python.json` (`dirs`, `jobs`, `isolate`: `test` for a process per
test; then no test has a group).

### Tasks

echo's own task system; tag `tasks` and its skill tell agents how to use it. Through `python _echo/echo.py run tasks`
(any read with `--json`):

| Command | What |
|---|---|
| `add TITLE --tier junior\|middle\|senior [--type T] [--label L] [--area A] [--dep ID] [--field K=V] [--body TEXT] [--backlog]` | make a draft task, print its id; refused without a tier or a direct `--field agent=A --field model=M` (a backlog item needs none) |
| `backlog TITLE [--body TEXT]` / `backlog close ID --by CHAIN` / `backlog reopen ID` / `list --backlog` | write into the backlog; close an item into the chain made from it (status `closed`); undo that; the items still lying there, newest first |
| `backlog adopt` | tasks labelled `backlog` before the backlog existed become items |
| `release ID [--priority N]` | the task and every draft it depends on go to `open`, the runner's pool; `--priority`: set that priority on every unfinished task of the chain (replaces what they had) |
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

Model tiers: `tiers` in `_echo/config.json` defines the agent and model of `junior`, `middle` and `senior`, all three
(`{"tiers": {"junior": {"agent": "claude", "model": "haiku"}, "middle": {...}, "senior": {...}}}`); a project without
them gets a clear error. A task made for an agent has a tier (the field `tier`) or a direct `agent` and `model`;
`run tasks add`, `run tasks release` and `mattflow plan` refuse otherwise, and the runner resolves the tier when it
starts the task; it does not start without the three tiers, and a task with no model waits in `open` with a problem. The
agent and the model come together from one place, the tier or the task's own pair, never mixed. Tasks made before tiers
existed: `run tasks tier-missing middle`. A task type whose `prepare` names the model (`own_model` in `tasks.d`: compress
and the matt-flow tests types) needs none; the make-it-faster and the chain-end task have tier `middle`, the
merge-dev task `senior`, an owner check has its work's tier but at least `middle`.

No epics: a chain of tasks ends with a task that depends on the rest. Statuses `draft`, `open`, `work`, `repeat`,
`blocked`, `done`, `dropped`, `closed` (a backlog item that went into a chain);
other bundles add theirs in `_echo/scripts/tasks.d/<name>.json`. A section with `--opens-at` shows once the task
reached that status. The database is `_echo/tasks/tasks.db` in the main checkout, not committed; slots use it too.
`chain ID suspend|resume` (ID: a chain's root or any task in it) puts a whole released chain out and back: the runner
starts no task and no next step of it, a task running finishes its current step and waits, statuses stay, slots stay
reserved (`run slots status`: held by a suspended chain); `list`, `show`, `chains`, `run runner status` and Studio mark it.
`release ID --suspended` releases a chain that stays out until `chain ID resume`.
`chain ID sync` pulls dev into a running chain on request (the exception: normally a chain meets dev when it is
merged): the chain is suspended for a new open task of the type `sync` (priority 10, outside the chain), which a
workflow bundle gives its steps (matt-flow); when that workflow calls `chain ID synced` the chain resumes by itself,
unless it was suspended by hand before (or with `suspend` during the sync): then it stays suspended, synced. `list`,
`show`, `chains`, `run runner status` and Studio show it suspended for sync #N; the sync task dropped leaves the chain
suspended.
The field `priority` (an integer from -10 to 10, 0 by default; `field ID priority N`, `release ID --priority N` for
every unfinished task of the chain, `priority` per task or per plan in `mattflow plan`) makes a task more likely to be
taken: among the ready open tasks the runner draws a priority level at random, each level weighing 1.5 ** priority
however many tasks it holds, and takes the lowest id of the level, so a low-priority task still gets its turn and
equal priorities go by id as before. Sessions to continue and `repeat` tasks go first, whatever their priority.
`list` shows `pN`, Studio a tag.
With `ECHO_TASK_SCOPE=ID` a caller changes only task ID and the tasks it made; it reads those, what they depend on,
the tasks those made in turn, and every backlog item (`list --backlog`, `show ID`). `run tasks status` is the
person's dashboard: it reads the whole project and writes nothing, and a task run may not ask for it (core runs it
through the `echo:status` trigger on the person's behalf; a run reads its view with `show ID`). Triggers:
`echo:task-created`, `echo:task-changed`, `echo:finding-added`, `echo:task-pre-move`
(a failure refuses the move), `echo:task-moved`; scripts get `ECHO_TASK_ID` and, for moves, `ECHO_TASK_FROM`,
`ECHO_TASK_TO`.

### Matt's workflow

`matt-flow` adds tag `plan`: grilling, domain-modeling, to-spec and `plan-tasks` lead from an idea to a spec and
then to a chain of draft tasks (`python _echo/echo.py run mattflow plan FILE.json`). `plan-tasks` first derives the
unit of work (one result, one check, its reach) and shows it, merges before it splits, lets same-code-path tasks merge,
puts `after` only between tasks on the same functions, gives each task a tier and makes nothing before the user's yes;
the plan file needs `unit` and a `tier` (or `agent` and `model`) per task; the unit is written into each work task, where
its agent reads it. Released and run by the runner:
each `work` task in its own slot on `task/<id>` from `chain/<name>`; after hand-in the test wishes, then uncommitted
changes go back to the agent. Then an `owner-check` task (cache TTL 5m) reads the work and writes OK or CHANGES with
notes. Agents never run tests (they build and lint): a `tests` task after each owner check runs
the work's tests, those its chain owns in the owner catalog and its new ones (every speed, 5 minutes in all; over
it: back to the agent), then the project's tests but slow and very-slow (measured; 5 minutes; over it the agent picks the tests that matter, `run mattflow pick`, and those run within 3 minutes from
then on; `mattflow.budget`, `budget_pick`); the work also gets the costliest groups of its tests as a note, section
`group cost`, never red. Before the tests the chain's branch is merged into the work's (what other tasks merged into
the chain since; a conflict the merge rules leave goes back to the agent, the merge under way in its folder), so the
tests run on what the PR merges; the chain moved during the tests: they run again. Then one answer: CHANGES (up to 3 rounds) or red goes back to the same agent session as one
section `answer`, the check's notes and below them what the tests found, and the check and the tests run again (99
rounds of red: blocked); OK and green open a PR into the chain's branch (5 refused PRs: blocked) and merge it. Findings of the chain reach the next tasks through a cheap model
(the tier junior, or `findings_agent` and `findings_model` together in the `mattflow` settings of `_echo/config.json`).

The chain's hand-in: the `chain-end` task (after every tests task, before `merge-dev`) makes it all work together. Then the
chain's tests run, fast and medium only, against the dev branch, within 10 minutes (`mattflow.budget_end`). Tests
that were only too-slow in that parallel run run again alone (with 15 s or more left); passed alone is green, still
too-slow goes back to the agent (it may be the load), 3 times, then blocked for a person. Over the 10 minutes: back to the
agent to make them faster, 3 times, then blocked for a person; red: back to it. Green: the filler takes the time
left, at least 3 tests, so the hand-in may run past the 10 minutes by their time. Each test the filler lists becomes
a draft task with the commit, the tier middle and the chain's label (a task already there for that test gets the
commit added); the filler never blocks, and a filler that did not run says so in the section `filler`. Then a PR
brings `chain/<name>` to the dev branch.

The merge into dev: the chain's last task (`merge-dev`, tier senior, after `chain-end`; the one `run tasks release`
takes) merges that PR with no person involved; one merge-dev task merges at a time, the others wait. In a slot on
the chain's branch the dev branch is merged into it (a merge commit, never a rebase); its agent resolves the
conflicts, keeping both sides, builds, lints and commits. The merge must be concluded (no conflict marker left, the
dev commit inside) and lose nothing of either side, the chain's or the dev branch's (a file one side changed may not
end as the other side's version; every line either side added stays; a file the agent names in the field
`changed_on_purpose`, saying why in its result, is spared both), or it goes back. The dev branch is fetched again before and after the tests: what came in is merged and tested (conflicts:
back to the agent). When the merge changed the chain, its tests run again on the merged code under the hand-in's
rules (10 minutes, fast and medium, too-slow alone, the same rounds; the filler only when the agent changed
something). Those are the chain's own tests (`--task`): a dev branch's test over code the chain changed runs only
when the filler picks it. Then the branch is pushed and the PR squash-merged, merge-dev's result as the body,
with `--match-head-commit` (only the commit tested lands). The lock covers merge-dev tasks, not a person merging
into dev: branch protection's "require branches to be up to date" closes that. Refused: closed, or a permission, a
review or a base branch policy a person gives: blocked; the dev branch moved with conflicts: back to the
agent; else (dev moved cleanly, a status check, git or gh failing) the finish runs again after a wait
(`merge_retry_seconds`, 60, times the attempts) in a session without a model; 5 attempts, then blocked. After the
merge, each step once and written into the task: `run tests merged CHAIN --into DEV` (`--conflicts` when there were
any), `echo:merged-dev CHAIN COMMIT` (the PR's merge commit), then the chain's branch is deleted; a failing step never
undoes the merge. A finish cut short, or a blocked merge a person fixed: `python _echo/echo.py run mattflow
finish-merge TASK`. Slow tests run in no chain; they run at release.

The release: a person makes and releases it, `python _echo/echo.py run tasks add "Release" --type release` (tier
senior unless another is named) and `run tasks release ID`; one release at a time. Its agent works in a slot on its
own branch `release/<id>` made from dev: reads what came in since the last version, builds, lints and, for semver
without a bump script, names the bump (`run tasks field ID bump minor`). After it hands in, every fast, medium and
slow test and every test tagged `staging` (whatever its speed) run on its branch within 30 minutes together
(`mattflow.budget_release`), the tests not measured yet first; very-slow tests not tagged `staging` never. No test
run is never green. Over the budget its job is to make the tests faster in its slot and commit; 3 times, then
blocked. Red goes back to it, 5 times; too-slow only runs again alone, as at the hand-in. Green: its commits
(written into the task: nobody reviews them; fewer tests than at the start blocks) go to dev, the tested commit is
merged into the staging branch (in the folder that holds it, which must be clean, else in the slot; a conflict there
blocks for a person), and core makes the version (`version make`: `echo:new-version`, the tag, the push,
`echo:version-published`). Then the staging branch is merged back into dev. A merge-dev waits while a release's gate
runs; a blocked release holds the next one (its section `waits` says so). Blocked, or to run the finish again:
`python _echo/echo.py run mattflow finish-release TASK`. `run release` stays as it was, a manual release that
bypasses this gate.

Stale tests: matt-flow binds `python _echo/echo.py run mattrefresh merged-dev CHAIN COMMIT` to `echo:merged-dev`. After
each merge it reads dev's actuality (`run tests list --json`; a failing list or a tests bundle older than 12 is an error
in the merge's section `merged-dev`): tests at or below 0.5 that the filler can pick (measured, not very-slow,
classified) and no `tests-refresh` task in draft, open, work or repeat (a blocked one does not hold it back) and none
dropped in the last `draft_pause_hours` (24): a draft of that type. It is never released automatically. Released, it
runs without a model in a slot on its own branch `refresh/ID` at the dev branch's head: only the filler
(`run tests run --task --fill`: the lowest actuality, shuffled, never very-slow, `budget_refresh`, 600 s). Each failing
test becomes a draft fix task with the commit and tier `middle` (a `seen again` line on a task already there); the runs
go to dev's actuality without decay (`run tests merged refresh/ID --into DEV --no-decay`: no code was merged); the slot
goes back. A filler that did not run, or a merge of the runs that failed, blocks the task and keeps the slot and branch
(the filler does not run again). The same hook drafts "make the tests faster" (tier `middle`, none not gone, none
dropped lately) when the load-adjusted medians of the fast and medium tests, summed and divided by `release_parallel`
(1), add up to over 70% of `budget_release` (1800 s, the release's tests budget).

A `sync` task (`run tasks chain ID sync`, by hand; tier senior) waits until no step of the chain runs (and while the runner's
status cannot be read; the runs a dead runner left open keep it waiting too, until the runner starts again and
finishes them), refuses a local `chain/<name>` that has diverged from origin's, then its agent merges the dev branch
(`branches.dev`) into `chain/<name>` and into the branches of the chain's work tasks still in progress that
a clean folder holds, resolves the conflicts and refreshes the installed echo copy (`python echo.py install .` +
`bundle upgrade` in echo's own repo, `bundle upgrade` where the chain changes `_echo/`). The chain's branch gets its
own slot, or a worktree in `<project>.sync/ID` when all slots are taken (prepared by the `echo:slot-created`
scripts); a dropped sync's folder is freed by the next matt-flow step that takes one. Task branches with uncommitted changes or
no folder (slot given back) are not merged: their tasks get a section `dev not merged`, the sync's result lists
them. After hand-in every branch must hold dev with nothing left uncommitted, the tests of each merged branch run
against dev (red: back to the agent; in a task's branch only the tests that passed before the merge, measured at
prepare: the rest is that task's unfinished work and the result lists it), the branches are pushed, each merged task gets a section `dev merged` (its
agent re-reads before going on) and the chain resumes.

### Runner

One runner per project runs the task graph: `python _echo/echo.py run runner start [--threads 8] [--detach]`,
`stop`, `status [--json]`, `log [--task ID]`. It takes `open` tasks whose dependencies are done, calls the task
type's `prepare` script, starts the agent (task fields `tier`, `agent`, `model`, `effort`, `fallback`; there is no default model: a task with none is `blocked`), and after the
session calls `finish` and looks at the status. No timeouts; all its state is in the tasks database, so a restart
continues the same sessions. A task moved to `dropped` stops its agent. An agent whose chat has not grown for 30
min (no command running), or whose one command runs over 4 h, is stopped and its session continued; twice in a
row: `blocked`. `status --json` is for outside software: alive or not, the runs with their session ids and chat
files. Events are kept 30 days. Claude's prompt-cache TTL per session: `prepare`'s `ttl`, the task field `ttl`, or
`runner.ttl` (default `1h`; `5m` for one-prompt tasks); a session resumed after its TTL ran out is recorded as a
problem. A session queued to continue gets the task's notes set since its last run. Settings: `runner` in
`_echo/config.json`; details in `run runner --help`. A chain suspended for a sync
shows as such (`until sync #N pulled dev into it`) with the tasks bundle 11 or newer; with an older one the runner
shows it plainly suspended.

### Studio

One page for every runner on the machine: `python _echo/echo.py run studio open`, or
http://echo.localhost:4747 (http://echo.localhost too where port 80 is free). Nothing to install by hand: a runner
that starts makes sure Studio runs and is not older than its project's, and installs it into the user's folder
with autostart at logon (Windows `HKCU\...\Run`, Linux a systemd user unit or `crontab @reboot`, macOS a
LaunchAgent). Runners beat to it every 10 s; the page lists them all, running or not, shows a project's runs in
work and last events; its pipeline first: a Pipeline tab draws the project's `echo status --json` in its three
blocks, in work -> done, not in dev -> in dev, not in a version, with a Refresh button (it loads when opened, never polls); its tasks as a filtered table and as a dependency graph, the backlog as a list of its own (newest first, closed items with their chain), each task's card with sections,
fields, findings and log (draft tasks included); a tests tab (id, group, measured speed, state, actuality on dev, last run and
its commit; sortable, by actuality first); open problems of the project in red on top; and starts, stops or forgets a runner. It listens on 127.0.0.1 only and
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
Relay networking.           <- text before any header: the area's common text (of *: served with every prompt)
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
| `hook session` | what the agent's hook prints: the index; nothing when `ECHO_AGENT_JOB=tool` |
| `layout` | move the old shared files of `_echo/` into files of their own; after a merge, resolve the conflicts they give |
| `migrate` | list what the project must change; exit 1 if anything |
| `version` | installed echo version and the version the project migrated to |
| `status [--json] [-v]` | in work, done and not in dev, in dev and not in a version, and what holds it (see Status) |
| `version next\|make [--bump B]` | the project's next version; `make`: on the staging branch `echo:new-version`, tag, push, `echo:version-published`; nothing to release: exit 3 |
| `migrations [done]` | print the pending echo migrations (exit 1 if any); `done` marks them applied |
| `new AREA [--tag T ..] [--file NAME.md]` | create `knowledge/AREA/TAG.md` per tag (or NAME.md with them all) |
| `set AREA [--tag T] TEXT [--ref ID] [--file NAME.md] [--local]` | replace a common/tag text in its own file (or NAME.md); AREA `*` = any area; `--local`: see "Developing echo" |
| `unset AREA --tag T [--ref ID] [--file NAME.md]` | remove a tag text |
| `area\|tag add NAME DESC`, `area\|tag describe NAME DESC`, `area\|tag remove NAME` | core: dictionaries; with the catalog remove also deletes its knowledge |
| `hint add [--area A] [--tag T] [--sha SHA] TEXT` | agent: leave a hint |
| `request area\|tag NAME REASON [--sha SHA]` | agent: ask for a new area/tag |
| `hint list [--all]`, `hint resolve ID applied\|rejected COMMENT` | review |
| `stats [--low N]` | hits per section, lowest first; requested sections with no text; searches, searches that found nothing, sections no search found |
| `skill add PATH`, `skill remove NAME`, `skill bind\|unbind NAME [--area A] [--tag T]`, `skill list` | catalog skills |
| `trigger add\|remove TRIGGER SCRIPT [ARG ..]`, `trigger list\|install\|check`, `trigger run TRIGGER [-- ARG ..]` | triggers; `check`: echo:bundles-changed if the bundles in HEAD changed |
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
  source (else `python echo.py install .`); installed bundles are at the source versions; knowledge text is marked local (below).
- `checks/echo_pr.py` (`echo:pre-pr`): a PR that changes `echo.py`, `echo_lib/` or `bundles/` adds
  `migrations/unreleased/<name>.md` (first line `bump: patch|minor|major`, then steps); a changed bundle has a
  new version; released migrations and `VERSION` change only on release.
- Versions: `versioning` semver, the bump from `_echo/scripts/release.py bump` (the biggest bump of
  `migrations/unreleased/`: major beats minor beats patch). `python _echo/echo.py run release` on the staging
  branch (main) pulls and runs `version make` as `pr.gh_user`. echo's `echo:new-version` subscriber
  (`release.py new-version`) moves `unreleased/` to `migrations/<version>/`, writes `VERSION`, refreshes `_echo/`
  and commits; the core tags that commit and pushes; the `echo:version-published` subscriber (`release.py
  published`) makes a GitHub release with the version's migrations as notes. Nothing in `unreleased/`: exit 3.
- Knowledge in echo's own repo: a rule for agents working on echo goes into `bundles/` (the owning bundle's knowledge,
  with a version bump and a migration), never only into this repo's `_echo/knowledge`. Here `set` refuses with a
  pointer to `bundles/` unless given `--local` (a fact about this repository only). A local text is stored with
  `[local]` at the start of every line (the line's indentation stays; the mark does not count toward the 500-char line limit); `prompt` and `search` serve it without the mark. `checks/echo_source.py`
  judges the lines a commit adds to `_echo/knowledge` one by one: each must start with `[local]`, unless the staged
  file is exactly what an installed bundle delivers. A hint (`hint add`) is a proposal for the owner to review, not
  knowledge, and works as in any project. Echo's source is a repo with `echo.py`, `bundles/` and
  `_echo/checks/echo_source.py` (a project that vendors all three is treated as echo's source); in any other project
  `set` works as usual and `--local` changes nothing.

Tests: `python -m tests` runs the suite in parallel (`python -m unittest` still works, one test at a time).
