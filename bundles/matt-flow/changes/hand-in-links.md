bump: minor
The workflow registers no owner of tests itself: the test its work made is linked when its agent hands the task in
(tasks tells `tasks:handed-in`, tests records the creator, the chain roots, the areas and the commit in the work's
folder). The work's finish runs that link once more in the work's folder through the shared contract (`tests owners
record --task`, idempotent: a link already made says nothing), so a hand-in that could not write (a broken adapter, a
torn catalog, a hand-in run from another folder) is recorded there instead; a failure, or ids that stay unowned, is
the work's section `owners`, never red. The tests the plan gives a task (`repair_tests`) are still bound at its start,
without the workflow's chain branch in the record: the chain's root comes from tasks at its hand-in. It requires
`tests >= 2` (the links at the hand-in) and `tasks >= 3` through it.
