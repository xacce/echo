bump: minor
`tasks:handed-in`: a hand-in tells the task's work context (`Store.work_context`: its id, type, title, status, areas,
the roots of every released chain that holds it - closed ones too: the chains table, deps and joined stay recorded,
so a closed chain is a fact and not a guess -, the branches its `chain:<name>` labels name (plan-tasks' convention,
overridable by the workflow), `folder` (the cwd its run was started in), `branch` (ECHO_TASK_BRANCH, which a
workflow's prepare puts in the agent's env) and its hand-in) to every unit that links something to the task. No task
field is read for it: a broken field value breaks neither the context nor the hand-in (the context is also built in a
guard: a failure is a warning and the hand-in stands, the point is not told). `chain_roots(TASK, live=False)` answers
every released chain a task was in, closed ones too; `knows(TASK)` says whether this clone's store holds it. Handlers
of the point record there (tests: the tests a task made, with its creator, chain roots, areas and commit) and write
only into the work's folder and branch; a repeated hand-in tells it again. The point is api 5: a unit contributing to
it needs `tasks >= 5`.
