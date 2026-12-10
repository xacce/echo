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
- The task is the feature: tests in files the branch changed since it left main belong to the task.
  `echo:pre-pr` runs `check --task`. After merge they are ordinary tests, selected by tags.
- Proof: a test passed on HEAD when its latest run on a commit whose diff to HEAD touches only ignored files
  passed. Any other change makes it stale. Dependency tracking per test is not attempted.
- Runs are local: `<git-common-dir>/echo-tests/runs.jsonl`, shared by worktrees and slots, never pushed.
  Reviewers and CI do not see them.
- Runs on a tree with uncommitted non-ignored changes are not recorded: their commit would not be the code.
- One core bundle `tests` (journal, selection, checks) and one bundle per language with an adapter script.
  Adapters are found by folder: echo's own `_echo/scripts/test-adapters/*.py` (from a bundle, a file changed by
  hand is overwritten by the next install) and the project's own `echo-tests/adapters/*.py` (`tests.adapters` in
  `_echo/config.json` changes the folder; install and upgrade never touch it, so a project writes its runner
  there). The same adapter name in both folders is an error naming both files: a name runs one adapter. A test id
  is `NAME:ID`.
- The adapter's contract, and `tests adapter check NAME` to prove it: `NAME.py list` prints JSON, one object per
  test with `id` (unique in the adapter) and `file` (from the repo root), optional `tags` and `group`;
  `NAME.py run IDS REPORT` runs the ids of the IDS file in that order and writes REPORT, `{ID: {"result":
  "passed" | "failed" | "skipped", "seconds": N}}`, optional per test `load`, plus `"$ordered": true` when that
  order was kept and `"$groups": {GROUP: {"seconds": N, "setup": N}}`. `adapter check` runs `list`, then `run`
  on one test, and says what is wrong: the JSON, a test without id or file, a repeated id, a missing result or
  seconds, a malformed `$ordered` or `$groups`. A test may fail there: the format is checked, not the test.
  First language: .NET (`tests-dotnet`), tests found by reading the C# sources (no
  build needed for `list` and the pre-commit lint), run with `dotnet test --filter FullyQualifiedName~ID`,
  results from TRX. `~` is a substring match: a test whose name starts with another's may run too; only the
  requested ids are recorded.

## Not done

- Exclusive tests run alone and after the others, but echo does not wait for the machine to be idle.
- Unity tests (batchmode runner), Rust, JS: adapters to write. Rust has no test categories; it needs a convention.
- Results visible to reviewers or CI (git notes or a pushed file).
