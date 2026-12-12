bump: patch

Bundle `matt-flow` 43: a work's owner check and its tests run in a folder that holds the work's branch. When the
work's slot went back and holds another task's branch (a step cut short after an old hand-in freed it, a chain moved
to another machine), a slot is reserved for the branch again and the work's field `slot` names it; all slots taken,
the step waits. Before, the check and the tests ran in whatever that slot held.
