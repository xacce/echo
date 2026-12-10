bump: minor

Bundle `tests` 11, `tests-python` 6, `tests-dotnet` 4: each test has an actuality 0..1 per branch in
`<git-common-dir>/echo-tests/actuality.json`. A recorded run that finished a test sets 1 on the current branch
(`run --branch B` names another); a killed test changes nothing. `run tests merged BRANCH --into INTO
[--conflicts]`: INTO takes the max per test; into the dev branch every test not run in BRANCH then loses 0.1 (0.2).
`run tests list` shows the actuality on the dev branch (`--branch B`, `--json` key `actuality`).
`run tests run --fill --budget S` fills the time left with the least actual tests on the dev branch (at least 3, no
very-slow, shuffled, `--seed N`); its outcomes never change the exit code and print as lines
`filler failed|order-dependent|too-slow: ID at COMMIT`. Adapters run the ids in the order given where they can
(tests-python does; dotnet test cannot).
1. `python _echo/echo.py bundle upgrade`.
2. Nothing to convert: without actuality.json every test has 0; the first runs set it.
3. A custom adapter: run the ids in the IDS file's order where the framework allows, so a filler run is shuffled.
4. echo's flows do not call `merged` yet: whoever merges a branch calls `python _echo/echo.py run tests merged
   BRANCH --into INTO`, with `--conflicts` when it resolved conflicts.
