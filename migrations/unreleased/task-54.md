bump: minor

Bundle `tests` 9, `tests-python` 5, `tests-dotnet` 3: test actuality and the filler.
Each test has an actuality 0..1 per branch in `<git-common-dir>/echo-tests/actuality.json`: a recorded run that
finished it sets 1 on the current branch. `run tests merged BRANCH --into B [--conflicts]` after a merge: B takes
the higher per test; into the dev branch every test not run on BRANCH then loses 0.1 (0.2 with conflicts); then
BRANCH's record is dropped (dev and staging keep theirs); a branch that is not one is refused. `run tests list`
shows the actuality on the dev branch (`--branch B`). `run tests run --budget S --fill` fills the time left with the
least actual tests (at least 3, shuffled; the run may go past the budget; a failed or too-slow one runs again alone
and that result is recorded, a too-slow not confirmed alone is not); filler outcomes never change the exit code, the
section `filler at COMMIT:` lists them. An adapter's `run` gets the ids in the order to run them and reports
`"$ordered": true` when it kept it (else a filler test passing alone is flaky, not order-dependent).
`runs.jsonl` is shared by every worktree of a clone: lines that are not a test's run (another bundle
version's records, a torn line) are skipped instead of stopping every `run tests` command.
1. `python _echo/echo.py bundle upgrade`.
2. Nothing else: without `actuality.json` every test is at 0. A project's own adapter may keep the order and say so.
