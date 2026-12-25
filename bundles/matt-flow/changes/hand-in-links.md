bump: major
The workflow registers no owner of tests itself: the test its work made is linked when its agent hands the task in
(tasks tells `tasks:handed-in`, tests records the creator, the chain roots, the areas and the commit in the work's
folder and on its branch: every prepare puts the branch its slot is on in the agent's env, ECHO_TASK_BRANCH). The
work's finish runs that link once more in the work's folder through the shared contract (`tests owners record --task`,
idempotent: a link already made says nothing), giving the chain branch its `chain:<name>` label names, so a hand-in
that could not write (a broken adapter, a torn catalog, a hand-in run elsewhere or on another branch) is recorded there
instead; a failure, or ids that stay unowned, is the work's section `owners`, never red. The tests the plan gives a
task (`repair_tests`) are still bound at its start, without the workflow's chain branch in the record: the chain's
root comes from tasks at its hand-in. It requires `tasks >= 5` and `tests >= 8`. Whose a red
test is (the tests step) is read by the roots of the work's chains, or by the chain's branch in a record from before
roots. The unit is api 7: the exported `flow`
module changed - `record_owners` is gone (the finish's retry is `retry_owners`) and `bind_tests` is `(task, cwd)` (no
chain) - a breaking change for its users. `slot_env(cwd)` is new.
