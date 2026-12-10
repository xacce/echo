bump: minor

Bundle `tests` 9, `tests-python` 5, `tests-dotnet` 3, `matt-flow` 14, `studio` 7: tests know their groups. An
adapter's `list` may report `group` (tests-python: the class; tests-dotnet: the fixture class; without it each test
is its own). A parallel run hands whole groups to parts, never splits one; a group with an exclusive member runs in
the exclusive pass, whole. Each measured group's cost is printed (wall time and its tests' sum; the ratio when the
tests took 0.5s or more) and kept as a record in runs.jsonl without a `test` key (adapter, group, wall, sum,
commit), so it weighs the group in the next split; `run tests list`/`list --json` carry the group and Studio's Tests
tab shows it. The matt-flow `tests` task reads the work's own groups' costs from that journal and puts them into the
work task as the section `group cost` (a note, not red).
1. `python _echo/echo.py bundle upgrade`.
2. A custom adapter keeps working as before (each test its own group, no cost line). For groups, report `group` per
   test in `list` and `"_groups": {GROUP: SECONDS}` in the `run` report; under tests-python's `"isolate": "test"`
   the key is a test's id, so no group cost is printed.
3. Old `runs.jsonl` files are read as before; group records are new, nothing to convert. The numbers are local to the
   clone and share the load of the run that measured them: compare them within one quiet run.
4. Put a new test into the group whose preparation it uses, and clean up after it.
