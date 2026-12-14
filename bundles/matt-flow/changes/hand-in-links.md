bump: minor
The workflow registers no owner of tests: the test its work made is linked when its agent hands the task in (tasks tells
`tasks:handed-in`, tests records the creator, the chain roots, the areas and the commit), so a work's finish only checks
what it always checked (the test wishes, uncommitted changes, its tests task). The tests the plan gives a task
(`repair_tests`) are still bound at its start, without the workflow's chain branch in the record: the chain's root
comes from tasks at its hand-in. It requires `tests >= 2` (the links at the hand-in) and `tasks >= 3` through it.
