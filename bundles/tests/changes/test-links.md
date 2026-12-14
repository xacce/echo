bump: minor
The owner catalog holds links, not just owners: TASK.json gains `roots` (the roots of the chains going that held the
task when it was handed in - a closed chain's root stays, so the link outlives the chain), `created` (each test the
task made -> the commit the hand-in found it at, written once and never without a commit), `required` (ids a task was
given to run: `owners bind`, a repair) and `selected` (reserved for picks; `tests` is their union), its `areas` and
`task`; `chain` stays for a file from before roots. A file must name its own task (a mismatch is named and the catalog
is read whole) and its bases must hold ids it lists. A hand-in links the task's new tests: tasks tells
`tasks:handed-in` the task's work context and tests' handler runs the link with it (the workflow registers no owner
itself). A test is new by its id, never by the file it lies in: the files a branch's own first-parent commits changed
since it left its base (the latest merge-base HEAD has with the task's chain branches - the branches its `chain:<name>`
labels name, local or origin's, so neither a stale local branch nor a stale remote one widens it) decide, and an id
already in its file at the base (looked up by its last name) is not new - an old unowned test in a file the task
edited stays unowned; a repeated hand-in adds its newer ids without moving an older test's author or commit, and a
record from before roots/areas gains them when the hand-in has them (its old tests keep no `created`: their author
stays null). The link is written in the task's work folder only: a hand-in run elsewhere writes nothing and warns
("the hand-in stands"); what the hand-in linked or left unowned is printed as `tests: ... (the hand-in stands)`.
`owners --root ROOT` reads the links of a chain, closed too; `owners --json` adds each row's `author`, `basis`,
`roots` and `commit` (existing keys stay); the text row marks a chain as `root #N`/`roots #N, #M` and a given or
picked test as `required`/`selected`; `owners --chain C` reads records from before roots only and says so on stderr when
the catalog holds records with roots. `owners bind` writes `required`, never `created`. The pre-commit lint lists no
adapter when every staged file is one the tests unit ignores (docs, echo's own data). The unit is api 2 and needs
`tasks >= 3`: a unit that relies on the links (matt-flow) requires `tests >= 2`.
