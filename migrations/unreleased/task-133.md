bump: minor

Bundle `tests` 6, `tests-python` 3, `matt-flow` 10, `studio` 5: a test's speed is measured, never tagged. Its speed
is the median of its last 5 load-adjusted times in runs.jsonl; a test without runs is new and runs once with the
very-slow limit. A speed tag in a source is ignored and `run tests lint` (pre-commit) refuses it. A test whose median
moves to a slower speed passes and echo makes a draft task "make test ID faster". `run tests list` and Studio's
Tests tab show the speed and the median it comes from.
1. `python _echo/echo.py bundle upgrade`.
2. `python _echo/echo.py run tests lint` lists every test whose source still has a speed tag (`fast`, `medium`,
   `slow`, `very-slow`). Remove those tags from the sources and keep the other tags: Python `@tags("fast")` goes
   away, `@tags("slow", "exclusive")` becomes `@tags("exclusive")`; C# `[Category("fast")]` (also
   `[Trait("Category", "fast")]`, `[TestCategory("fast")]`) goes away. Change no test otherwise. Run `lint` again
   until it passes, then commit.
3. Nothing else: the runs already in `<git-common-dir>/echo-tests/runs.jsonl` give the tests their speed
   (`run tests list` shows it); tests without a run there are new until their first run.
4. A project rule that selected by a speed tag (e.g. `check --tag fast` in `_echo/triggers.txt`) keeps working and
   now selects by the measured speed.
