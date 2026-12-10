bump: minor

Tests: groups. The adapter's `list` may give a `group` per test (tests-python: the class, none with `"isolate": "test"`;
tests-dotnet: the fixture class, the classes of an xUnit `[Collection]` as one); a test without one is its own group.
A parallel run hands whole groups to the parts, never part of one, and borrows no more slots than the longest group
leaves room for. After a run the costliest groups are printed (wall time against the sum of the tests' times, and the
group's setup) and kept, one record per group, for groups whose tests all passed. `run tests list` shows the group,
`run tests groups [SELECT] [--all]` the last costs. Costs: the Python adapter only for now; tests-dotnet reports groups
but no times. matt-flow's tests task gives the work agent the costliest groups of its own tests as the section
`group cost` (a note, never red). Bundles tests, tests-python, tests-dotnet and matt-flow changed:
`python _echo/echo.py bundle upgrade`. A project's own adapter keeps working; to use groups it adds `"group"` to its
`list` and may add the key `"$groups"` (`{GROUP: {"seconds": N, "setup": N}}`) to its `run` report (contract in
`run tests --help`).
