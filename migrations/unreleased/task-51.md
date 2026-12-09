bump: minor

Tests: groups. The adapter's `list` may give a `group` per test (tests-python: the class; tests-dotnet: the fixture
class); a test without one is its own group. A parallel run hands whole groups to the parts, never part of one. After
a run the cost of each group is printed (wall time against the sum of its tests' times) and kept; `run tests list`
shows the group, `run tests groups [SELECT]` the last costs. matt-flow's tests task gives the work agent the numbers
of its own groups as the section `group cost` (a note, never red). Bundles tests, tests-python, tests-dotnet and
matt-flow changed: `python _echo/echo.py bundle upgrade`. A project's own adapter keeps working; to use groups it
adds `"group"` to its `list` and may add `"group_seconds"` to its `run` report (contract in `run tests --help`).
