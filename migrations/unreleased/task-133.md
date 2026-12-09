bump: minor

Bundle `tests` 6, `tests-python` 3, `matt-flow` 10, `studio` 5: a test's speed is measured, never tagged: the
median of its last 5 load-adjusted times in runs.jsonl. A test without runs is new: it runs once with the very-slow
limit. A run is too-slow only over the next slower speed's limit, at most 4x its own (headroom, as the
tags had). `run tests lint` refuses a speed tag. A test whose median moves slower passes and echo makes a draft task
"make test ID faster". `run tests list` and Studio's Tests tab show the speed.
1. `python _echo/echo.py bundle upgrade`.
2. `python _echo/echo.py run tests lint` lists every test whose source still has a speed tag (`fast`, `medium`,
   `slow`, `very-slow`). Remove those tags, keep the others: `@tags("slow", "exclusive")` becomes
   `@tags("exclusive")`; C# `[Category("fast")]` (also Trait/TestCategory) goes away. Run `lint` until it
   passes, then commit.
3. Nothing else: the runs in `<git-common-dir>/echo-tests/runs.jsonl` give the speeds (local to each clone); a test
   without one selects as very-slow outside its task until its first run (`run tests run --unmeasured` measures
   them all once). Runs without a load multiplier (before
   tests 5, tests-dotnet) count unscaled.
4. A rule that selected by a speed tag (e.g. `check --tag fast` in `_echo/triggers.txt`) now selects by the
   measured speed.
