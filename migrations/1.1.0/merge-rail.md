bump: minor

tasks 20, matt-flow 31: the merge rail. A task that merges gives the rail what it merges into which folder; the rail settles it by `mattflow.merge`, ends the task without an agent when nothing is left, else (or when its finish sends it back) spawns an agent task of the same type with every field, the notes and a `merge plan`. merge-dev and sync ride it; post-merge-tests and land follow a handed-off merge by `resolved_by` (no field is rewritten). `tasks spawn` opens the new task at once also when its parent is not a draft. Nothing to do on upgrade.
