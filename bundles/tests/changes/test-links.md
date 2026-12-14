bump: minor
The owner catalog holds links, not just owners: TASK.json gains `roots` (the roots of the chains going that held the
task when it was handed in - a closed chain's root stays, so the link outlives the chain), `created` (each test the
task made -> the commit the hand-in found it at, written once and never without a commit), `required` (ids a task was
given to run: `owners bind`, a repair) and `selected` (reserved for picks; `tests` is their union), its `areas` and
`task`; `chain` stays for a file from before roots (a new record has roots only, `--chain` is the base of a record
now). A file must name its own task (a mismatch is named and the catalog is read whole) and every id of a base must be
in its `tests`. A hand-in links the task's new tests: tasks tells `tasks:handed-in` the task's work context and tests'
handler runs the link with it (the workflow registers no owner itself). A test is new by its id, never by the file it
lies in: the files the branch's own first-parent commits changed since it left its base decide - `--base` when given,
else the latest merge-base HEAD has with the task's chain branches (the branches its `chain:<name>` labels name, local
or origin's, so neither a stale local branch nor a stale remote one widens it), else `--chain`'s branch, else dev; one
commit is computed and every rule (new files, ids at the base) measures from it - and an id already in its file at the
base is not new: its method and, when the id names one, its class must appear there as words (the file of the base is
read once; a file absent there holds no old test). Nothing of test code is parsed, so a new test reusing an old class
and method name, or a name only in an old comment, reads as old and stays unowned. `--task` selection uses the same
rule and the same base (its chain branches from ECHO_TASK_SCOPE's context, else dev; with no base.json the old file
rule holds). A repeated hand-in adds its newer ids without moving an older test's author or commit, and a record from
before roots/areas gains them when the hand-in has them (its old tests keep no `created`: their author stays null; a
record whose task never hands in again - a closed chain or finished task - keeps no roots and `owners --root` cannot
find it: which closed chain a task worked in cannot be told afterwards). The link is written only in the work's folder
and on its branch (`folder`/`branch` of the point's context): a hand-in run elsewhere - even in a folder that is gone
- or on another branch writes nothing and warns ("the hand-in stands"); what the hand-in linked or left unowned is
printed as `tests: ... (the hand-in stands)`. `owners --root ROOT` reads the links of a chain, closed too; `owners
--json` adds each row's `author` (the task whose record made the test, any record's: a test a task was given shows the
one that made it), `basis`, `roots` and `commit` (existing keys stay); the text row marks a chain as `root #N`/`roots
#N, #M` and a given or picked test as `required`/`selected`; `owners --chain C` reads records from before roots only
and says so on stderr (JSON too) when the catalog holds records with roots. `owners bind` writes `required`, never
`created`. The pre-commit lint lists no adapter when every staged file is one the tests unit ignores (docs, echo's own
data). The unit is api 2 and needs `tasks >= 3`: a unit that relies on the links (matt-flow) requires `tests >= 2`.
