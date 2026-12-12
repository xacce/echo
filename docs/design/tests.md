# Tests: classification, runs, proof per commit

Status: implemented (see README, section Tests).

## Why

Tests are run when they are needed and not again on the same code. A PR is not opened while the tests its task
added or changed have not passed. Every project builds its own pipelines from the same pieces: tags, selection,
a run journal and a check.

## Decisions

- Tags live in the code, as the test framework's categories. A separate registry would drift from the code.
  Load per resource is optional (cpu/gpu/disk low|mid|high, none = low); perf and exclusive are flags. Other
  categories are ignored.
- Speed is measured, never tagged (owner's decision, task 133: agents moved other tasks' tests to a slower speed
  to get through). A test's speed (fast, medium, slow, very-slow) is the median of its last 5 load-adjusted times
  in the run journal, by the speed limits; a new test runs once with the very-slow limit. A run is red only over
  the next slower speed's limit: a median sits close to its limit, and the tags had that headroom (one red run with
  51 tests under load). A speed tag in a source is refused by lint and ignored by runs. A median
  that moves to a slower speed is no red: the test moves and echo makes a draft task to make it faster.
- The task is the feature: its tests are the ones its chain owns in the owner catalog (below), not the ones in the
  files it changed. The old file rule made an agent own every test in a file it touched (task 50: one edit picked the
  whole tests/test_runner.py) and red for tests it never wrote. `echo:pre-pr` runs `check --task`. After merge
  they are ordinary tests, selected by tags.
- matt-flow's tests step: the task's own tests (`--task`, every speed) within its budget (300 s; over: the task's
  problem, back to the agent); green, then the project's fast and medium tests within the budget (over: not the
  task's problem, the agent picks the tests that matter, run within budget_pick, 180 s). Nothing is added by file:
  a test the task edited that another task owns is an ordinary test (fast or medium: in that second run).
- Proof: a test passed on HEAD when its latest run on a commit whose diff to HEAD touches only ignored files
  passed. Any other change makes it stale. Dependency tracking per test is not attempted.
- Runs are local: `<git-common-dir>/echo-tests/runs.jsonl`, shared by worktrees and slots, never pushed.
  Reviewers and CI do not see them.
- Runs on a tree with uncommitted non-ignored changes are not recorded: their commit would not be the code.
- A run takes a budget in seconds (`--budget S`): over it the run is killed and exits 3. A run that would take long
  borrows free prepared slots and runs in parallel by itself.
- One core bundle `tests` (journal, selection, checks) and one bundle per language with an adapter script.
  Adapters are found by folder: echo's own `_echo/scripts/test-adapters/*.py`, where only a bundle may write - a
  file no installed bundle delivered (`file:scripts/test-adapters/NAME.py` in `_echo/bundles.json`) is refused by
  name with the move that fixes it, because a copy beside the new one would stop every tests command, the
  pre-commit lint too; without that record (an old or torn install) echo cannot tell and accepts the file. The
  project's own live in `echo-adapters/*.py` (`tests.adapters` in `_echo/config.json` changes the folder; install
  and upgrade never touch it, so a project writes its runner there, and a setting that points into `_echo` is
  refused - that folder is a bundle's and a file there would be refused as echo's, no way out). A `_`-prefixed
  file or `__init__.py` is a helper the adapter imports, not an adapter, in either folder. A name belongs to
  echo: the same name in both folders is an error naming both files, and the way out is another name, whose ids
  (`NAME:ID`) differ, so the journal, the actuality and the proof start over - never a silent shadow. Nor is an
  alias free: an own adapter named `pytest` beside the installed `python` one discovers the same files, so every
  test runs twice under two ids until `bundle remove tests-python`. A test id is `NAME:ID`.
- The adapter's contract, and `tests adapter check NAME` to prove it: `NAME.py list` prints JSON, one object per
  test with `id` (unique in the adapter) and `file` (the test's file from the repo root, forward slashes, no `./`
  or `//`, since `--task` and `lint` match it against `git diff --name-only`), optional `tags` and `group`; an
  adapter with no test yet prints `[]` and is fine. `NAME.py run IDS REPORT` runs the ids of the IDS file in that
  order and writes REPORT, `{ID: {"result": "passed" | "failed" | "skipped", "seconds": N}}`, optional per test
  `load`, plus `"$ordered": true` when that order was kept and `"$groups": {GROUP: {"seconds": N, "setup": N}}`.
  `adapter check` runs `list` (15s), then `run` on one test (the very-slow limit plus a minute, so a legal test is
  not cut off); each call's whole process tree is killed at its bound and the output read after - waiting for the
  pipes first is no bound, since a child the adapter started (dotnet's MSBuild) holds them - and a timeout is the
  problem it names (a list or a test waits on stdin, on a lock or on a build). It says what is wrong: the JSON, a
  test without id or file, a path that is absolute, backslashed or not canonical, a file that is not there, a
  repeated id, a missing result or seconds, a malformed `$ordered` or `$groups`. A test may fail there: the format
  is checked, not the test.
- First language: .NET (`tests-dotnet`), tests found by reading the C# sources (no build needed for `list` and
  the pre-commit lint), run with `dotnet test --filter FullyQualifiedName~ID`, results from TRX. `~` is a
  substring match: a test whose name starts with another's may run too; only the requested ids are recorded.
- A test's owner is the task that added it, in a catalog tracked in git, `_echo/tests/owners/`: a file per task
  (`TASK.json`: task, chain, areas, test ids), so parallel tasks never write the same file and never conflict,
  plus `base.json`, every id there when the catalog shipped (`tests owners base`, on the dev branch), no owner. At
  hand-in, before the tests step, matt-flow runs `tests owners record`: the adapters `list` the tests on the task's
  branch, as for any run, and every id in no catalog file whose file the branch changed since the chain's branch
  is new and written to the task's file with its chain and areas (merged with what
  the file had), committed on the task branch by echo, not the agent (only that file, so an agent's leftovers never
  ride along). It travels with the branch into dev. "In no catalog file" alone would hand the next task on a branch
  every id nobody recorded (a record that failed, a chain from before the catalog), and a wrong owner is never
  fixed: so such an id stays unowned and is named (the section `owners`) until `owners base` takes it. The rule
  goes by the file, not the line: a task that edits a file holding another task's unrecorded tests (that record
  failed) takes them too. Rare (it needs a failed record first), and an adapter gives only ids and files. Ids, not
  code: a renamed test is a new id (the old one stays where it was), adapters are unchanged and nothing is read from
  test code, so an engine adapter (Unity, Unreal, Godot) needs only `list`. Without `base.json` `record` refuses:
  every test would be the first task's. A record that fails is the work's section `owners`, never red: ownership is
  bookkeeping, not a gate. `tests owners [--task N|--chain C|--area A]` reads the files only.
- Selection by owner: `--task` is the tests of every catalog file (not `base.json`) the branch brought since it
  left the dev branch, plus the new ids `record` would take now (see above). A task's branch starts from its chain's branch, so that is its own file and those of the chain's
  tasks merged before it (the chain's tests, as the task asked); the chain's branch against dev has every task's.
  The chain is read from git, not from a name or an argument, so every caller of `--task` (the tests step, the
  chain's hand-in, the merge into dev, a sync, a refresh, the pre-pr check) follows with no change. The new ids
  keep a task's tests selected before its record runs (an agent's `list --task`, a project with no workflow that
  records). A file only tells a new id from an orphan there, never who owns a recorded test. Without
  `base.json` every id is unrecorded and only that new-id rule decides: `--task` is then the old file rule, task 50's
  case with it, and says so on stderr each time until `owners base` seeds the catalog (refusing would stop every
  project without a catalog at its PR check). `chain_records` diffs against the dev branch, never `ECHO_PR_BASE`: a
  task's base is its chain's branch, which already holds task 1's file. Areas are recorded only: no selection reads
  them until the owner says how.
- Perma red: a test that failed outside the responsibility of whoever ran it is marked in `_echo/tests/perma_red.json`
  (tracked in git; `tests perma add ID --why TEXT`, not committed). It is never selected, nor picked by the filler,
  so it stops coming back to agents that never touched it; only the task that fixes it runs it (--task) or a person
  names it (--id). The fix is deterministic: a `tests-repair` task (bundle tests-repair), started by a person, takes
  the perma red tests no work task still going was given, one work task per test file, and plans a matt-flow chain
  with the tests in the plan (`tests`). Each work task gets them bound at its start (`tests owners bind`: its catalog
  file, committed on its branch), so --task runs them whatever their speed, and its tests step runs only those and
  its new ones (an edited test of another owner is never the task's, so without the bind a chain that fixes tests
  would never run them). `owners record` at hand-in drops the ids the task deleted from its file and takes its
  tests, and those it deleted, out of perma red on its branch: they leave perma red on dev with the chain's merge.
- ARC (bundle arc), auto revert check: in matt-flow's tests step, every test that failed and is not the work's own
  runs again on a slot tagged ARC at the commit the work started from (an `arc` task takes the tests task's place).
  Passed there: the work broke it, back to the work. Failed there too: not the work's, perma red (`tests perma add`,
  committed on the work's branch). The ARC system knows nothing of matt-flow: a queue of (commit, tests) and per test
  passed or failed; the `arc` task type calls the script its task names with the results, so any flow can use it.

## Not done

- Exclusive tests run alone and after the others, but echo does not wait for the machine to be idle.
- Unity tests (batchmode runner), Rust, JS: adapters to write. Rust has no test categories; it needs a convention.
- Results visible to reviewers or CI (git notes or a pushed file).
