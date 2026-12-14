bump: minor
The owner catalog holds links, not just owners: TASK.json gains `roots` (the roots of every released chain that held
the task when it was handed in - a closed chain's root stays: the chains table, deps and joined keep it, so a closed
chain is found too), `created` (each test the task made -> the commit the hand-in found it at, written once and never
without a commit), `required` (ids a task was given to run: `owners bind`, a repair) and `selected` (reserved for
picks; `tests` is their union), its `areas` and `task`; `chain` stays for a file from before roots (a new record has
roots only, `--chain` is the base of a record now). A file must name its own task (a mismatch is named and the catalog
is read whole) and every id of a base must be in its `tests`. A hand-in links the task's new tests: tasks tells
`tasks:handed-in` the task's work context and tests' handler runs the link with it (the workflow registers no owner
itself). A test is new by its id, never by the file it lies in: the files the branch's own first-parent commits
changed since it left its base decide - `--base` when given, else `--chain`'s branch, else the latest merge-base HEAD
has with the task's chain branches (the branches its `chain:<name>` labels name, local or origin's, so neither a stale
local branch nor a stale remote one widens it), else the dev branch; one commit is computed and every rule (new files,
ids at the base) measures from it - and an id already in its file at the base is not new: its method and, when the id
names one, its class must appear there as words (the file of the base is read once; a file absent there holds no old
test). Nothing of test code is parsed, so a new test reusing an old class and method name, or a name only in an old
comment, reads as old and stays unowned. A tasks store that cannot be read refuses (the task's chain would be unknown,
never taken for none); a task this clone's store does not hold says so on stderr and the dev branch is the base. A
`--task` selection uses the same rule and the same base (its chain branches from ECHO_TASK_SCOPE's context, else dev;
without base.json the old file rule holds). A repeated hand-in adds its newer ids without moving an older test's
author or commit, and a record from before roots/areas gains them when the hand-in has them; the rest of an old
catalog is migrated once with `owners migrate` (below). The link is written only in the work's folder and on its
branch (`folder` and `branch` of the point's context: its run's cwd and the branch a workflow's prepare env named -
both must be there): a hand-in run elsewhere - even in a folder that is gone -, one that names no folder or no branch,
or one whose tree is on no branch (a detached HEAD) or another one writes nothing and warns ("the hand-in stands");
what the hand-in linked or left unowned is printed as `tests: ... (the hand-in stands)`. `owners --root ROOT` reads
the links of a chain, closed too; `owners --json` adds each row's `author` (the task whose record made the test, any
record's: a test a task was given shows the one that made it), `basis`, `roots` and `commit` (existing keys stay); the
text row marks a chain as `root #N`/`roots #N, #M` and a given or picked test as `required`/`selected`; `owners
--chain C` reads records from before roots only (the base of a record too) and says so on stderr, JSON alike, when
the catalog holds records with roots. `owners bind` writes `required`, never `created`. `owners migrate` is new: every
record from before roots gets the roots of the released chains the tasks store says its task was in (closed ones too)
and its areas; `created` stays out (an old test's author is unknown) and a file from before roots keeps its `chain`; a
record whose task this clone's store does not hold is left as it is and named. It is not committed: run it once on the
dev branch after the upgrade (echo's own catalog recorded before links is migrated that way; the release the project
still runs keeps writing `chain` records until it is upgraded). The pre-commit lint lists no adapter when every staged
file is one the tests unit ignores (docs, echo's own data). The unit is api 2 and needs `tasks >= 3`: a unit that
relies on the links (matt-flow) requires `tests >= 2`.
