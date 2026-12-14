bump: minor
The owner catalog holds links, not just owners: TASK.json gains `roots` (the roots of the chains the task made its tests
in - a closed chain's root stays, so the link outlives the chain), `created` (each test the task made -> the commit the
hand-in found it at, written once), its `areas` and `task`; `chain` stays for a file from before roots. A hand-in links
them: tasks tells `tasks:handed-in` the task's work context and tests' handler runs `owners record` with it (the
workflow registers no owner any more). A test is new by its id, never by the file it lies in: the files a branch's own
first-parent commits changed since it left its base (the task's chain branch when its workflow names one, else the dev
branch) decide, not what a merge brought in, and a repeated hand-in adds its newer ids without moving an older test's
author or commit. `owners --root ROOT` reads the links of a chain, closed too; `--json` gives
each test's `author`, `roots`, `areas` and `commit`; `owners bind` ties a test to a task to run (a repair) without
making it its `created` one. The unit is api 2 and needs `tasks >= 3`: a unit that relies on the links (matt-flow)
requires `tests >= 2`.
