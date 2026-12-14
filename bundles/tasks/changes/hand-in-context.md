bump: minor
`tasks:handed-in`: a hand-in tells the task's work context (`Store.work_context`: its id, type, title, status, areas,
the roots of the chains going that hold it at that moment - the one it heads and every one that holds it - the branches
its `chain:<name>` labels name, `folder` (the cwd its run was started in), `branch` (ECHO_TASK_BRANCH, which a
workflow's prepare puts in the agent's env) and its hand-in) to every unit that links something to the task. No task
field is read for it: a broken field value breaks neither the context nor the hand-in (the context is also built in a
guard: a failure is a warning and the hand-in stands, the point is not told). Handlers of the point record there
(tests: the tests a task made, with its creator, chain roots, areas and commit) and write only into the work's folder
and branch; a repeated hand-in tells it again. The point is api 3: a unit contributing to it needs `tasks >= 3`.
