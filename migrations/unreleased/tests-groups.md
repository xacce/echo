bump: minor

Tests know their groups: the tests bundle reads the optional `group` of an adapter's `list` (tests-python: the
class; tests-dotnet: the fixture class; without it each test is its own group), hands whole groups to the parts of a
parallel run and prints each group's cost after a run (its wall time against the sum of its tests' times); `run
tests list` shows the group. The matt-flow `tests` task writes the work's own groups' costs into the work task as
the section `group cost` (a note, not red). Bundle tests 5, tests-python 2, tests-dotnet 2, matt-flow 10.

    python _echo/echo.py bundle upgrade

A custom test adapter keeps working; give it a `group` per test in `list` and, when it can, a `_groups` wall time per
group in its `run` report so the cost line is not just the sum of its tests. Tests in a new group run separately:
put a new test into the group whose preparation it uses, and clean up after it.
